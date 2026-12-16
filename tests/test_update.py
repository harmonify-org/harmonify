import base64
import json
import os
import time
from datetime import datetime

import pytest

from harmonify import channel, cli, config, update
from harmonify.messages import en
from harmonify.system import files, secret_store

from test_index import end, hold, make


def _program(tmp_path, monkeypatch, bundle=False):
    """An installer's program folder this harmonify "runs from"; `bundle`: installed from an unpacked release zip."""
    p = tmp_path / "program"
    p.mkdir()
    files.mark(p, "program")
    source = {"main": "https://main.example", "files": "https://files.example"}
    if bundle:
        source = {"files": update.MAIN_HOST, "version": "0.3.0", "bundle": True}
    (p / "source.json").write_text(json.dumps(source), encoding="utf-8")
    monkeypatch.setattr(update, "program", lambda: p)
    return p


def test_update_refused_running_works_before_setup_and_helper_never_ran(tmp_path, monkeypatch, capsys):
    """Update is refused during a migration, works before setup, and a stuck helper record is reported once."""
    p = _program(tmp_path, monkeypatch)
    fetched = []

    def fetch(url):
        fetched.append(url)
        return json.dumps({"version": update.installed(), "files": []}).encode()

    monkeypatch.setattr(update, "fetch", fetch)
    m = make("Cool_20261025-100000")
    holder = hold(m.folder, "shared", "run")
    try:
        assert cli.main(["update"]) == 1
        assert "A migration is running" in capsys.readouterr().err and not fetched
    finally:
        end(holder)

    monkeypatch.setenv("HARMONIFY_CONFIG_DIR", str(tmp_path / "not-yet"))
    assert cli.main(["update"]) == 0
    assert f"harmonify {channel.label(update.installed())} is the newest" in capsys.readouterr().out
    # the manifest host is harmonify's own constant: a "main" written into source.json is never used
    assert fetched == [f"{update.MAIN_HOST}/manifest.json"] and not (tmp_path / "not-yet").exists()

    old = datetime.fromtimestamp(time.time() - 11 * 60).astimezone().isoformat()
    (p / update.HELPER).write_text(json.dumps({"what": "update", "state": "pending", "started": old}), encoding="utf-8")
    assert cli.main(["--version"]) == 0
    err = capsys.readouterr().err
    repair = "irm https://files.example/install.ps1 | iex" if os.name == "nt" else "curl -fsSL https://files.example/install.sh | sh"
    assert "its helper never ran" in err and repair in err
    assert not (p / update.HELPER).exists()
    update.write_helper(p, "update")
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().err == "" and (p / update.HELPER).exists()


def test_bundle_install_says_how_to_update_without_fetching(tmp_path, monkeypatch, capsys):
    _program(tmp_path, monkeypatch, bundle=True)
    monkeypatch.setattr(update, "fetch", lambda url: pytest.fail(f"fetched {url}"))
    monkeypatch.setattr(update, "start_helper", lambda *a: pytest.fail("started the helper"))
    assert cli.main(["update"]) == 1
    err = capsys.readouterr().err
    assert en.TEXT["install.repair_bundle"] in err
    assert "get.harmonify.example" not in err and "curl " not in err and "irm " not in err


@pytest.mark.parametrize("case", ["bundle", "url", "unreadable", "none"])
def test_repair_line_follows_how_harmonify_was_installed(tmp_path, monkeypatch, case):
    p = _program(tmp_path, monkeypatch, bundle=case == "bundle")
    if case == "unreadable":
        (p / "source.json").write_text("{", encoding="utf-8")
    if case == "none":
        monkeypatch.setattr(update, "program", lambda: None)
    host = "https://files.example" if case == "url" else "https://get.harmonify.example"
    url_line = f"irm {host}/install.ps1 | iex" if os.name == "nt" else f"curl -fsSL {host}/install.sh | sh"
    assert update.repair_line() == (en.TEXT["install.repair_bundle"] if case == "bundle" else url_line)


def test_no_secret_on_the_helpers_command_line(tmp_path, monkeypatch):
    """A saved proxy login never reaches the helper's command line, only the environment it gets."""
    config.config_dir()
    config.update(lambda data: data.update(proxy_login_for="proxy.corp:3128"))
    secret_store.put("proxy-user", "li")
    secret_store.put("proxy-password", "s3cret-Pw!")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp:3128")
    net = update.proxy()
    assert net == ("proxy.corp:3128", ("li", "s3cret-Pw!"))
    argv, env = update.helper_command(tmp_path / "install.ps1", [11, 12], tmp_path, net)
    launcher = base64.b64decode(argv[-1]).decode("utf-16-le")
    assert "-Proxy proxy.corp:3128" in launcher and "-WaitPid 11,12" in launcher
    assert not any("s3cret" in a or "li@" in a for a in [*argv, launcher])
    assert env["HARMONIFY_PROXY_USER"] == "li" and env["HARMONIFY_PROXY_PASSWORD"] == "s3cret-Pw!"
    assert update.script_env()["HTTPS_PROXY"] == "http://li:s3cret-Pw%21@proxy.corp:3128"  # Linux: the environment


@pytest.mark.posix  # Windows updates through its helper (update.start_helper), not this script
@pytest.mark.parametrize("script_exit", [130, 0])
def test_ctrl_c_waits_for_the_installer_then_says_how_it_went(tmp_path, monkeypatch, capsys, script_exit):
    """Ctrl+C waits for the installer script to restore or finish, then says how the update went; no script copy stays."""
    import subprocess

    from harmonify.cli import update as cli_update

    p = _program(tmp_path, monkeypatch)
    monkeypatch.setenv("HARMONIFY_CONFIG_DIR", str(tmp_path / "not-yet"))
    monkeypatch.setattr(update, "fetch", lambda url: json.dumps({"version": "99.0.0", "files": []}).encode())
    monkeypatch.setattr(update, "script", lambda data, files_host: b"exit 0\n")
    calls = []

    class Script:
        def __init__(self, argv, **kw):
            self.waits = 0
            calls.append(self)

        def wait(self, timeout=None):
            self.waits += 1
            if self.waits == 1:
                raise KeyboardInterrupt
            return script_exit

        def kill(self):
            calls.append("kill")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def communicate(self, *a, **k):
            return None, None

        def poll(self):
            return None

    monkeypatch.setattr(subprocess, "Popen", Script)
    assert cli_update.run([]) == script_exit
    out, err = capsys.readouterr()
    if script_exit:
        assert "The update failed: Stopped" in err and "curl -fsSL https://files.example/install.sh | sh" in err
    else:
        assert "Updated to harmonify 99.0.0." in out and "failed" not in err
    assert len(calls) == 1 and calls[0].waits == 2 and not list(p.glob(".update-*"))


def test_busy_check_says_couldnt_tell_with_its_own_code(monkeypatch):
    """The installers' busy check: 3 for a held lock, 4 (never a traceback) when it can't tell."""
    from harmonify.migration import index
    from harmonify.system import busy

    config.config_dir()

    def held(name):
        raise config.ConfigError.keyed("lock.busy", holder="harmonify setup")

    monkeypatch.setattr(index, "shared", held)
    assert busy.main() == busy.BUSY

    def broken(name):
        raise OSError("damaged")

    monkeypatch.setattr(index, "shared", broken)
    assert busy.main() == busy.UNKNOWN == 4
