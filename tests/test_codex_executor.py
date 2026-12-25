"""The external executor is mandatory and private; transport failure cannot leave the host running."""

import json
import os
import sys
from pathlib import Path
import shutil
import tempfile
import subprocess
import threading
from types import SimpleNamespace

import pytest
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from harmonify.ai.codex.executor import Bridge, REFUSED
from harmonify.system import box

NATIVE_BOX_AVAILABLE = box.available  # isolate replaces ordinary tests' availability, not this native precondition.


def echo(tmp_path):
    return Bridge([sys.executable, "-I", "-u", "-c", "import sys; [print(line.strip(), flush=True) for line in sys.stdin]"],
                  {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "WINDIR")}, tmp_path)


def test_executor_transport_requires_a_private_capability_and_rejects_browsers(tmp_path):
    with echo(tmp_path) as bridge:
        with pytest.raises(InvalidStatus):
            with connect(bridge.url.rsplit("/", 1)[0] + "/wrong"):
                pytest.fail("untrusted client connected")
        with pytest.raises(InvalidStatus):
            with connect(bridge.url, origin="https://example.invalid"):
                pytest.fail("browser connected")
        with connect(bridge.url) as client:
            client.send(json.dumps({"id": 1, "method": "owned-probe"}))
            assert json.loads(client.recv(timeout=5)) == {"id": 1, "method": "owned-probe"}
            with pytest.raises(InvalidStatus):
                with connect(bridge.url):
                    pytest.fail("a second client connected")


def test_executor_failure_ends_the_host_without_starting_another_executor(tmp_path):
    marker = tmp_path / "host-alive"
    host = ("import pathlib,time; "
            f"p=pathlib.Path({str(marker)!r}); "
            "p.write_text('started'); time.sleep(1); p.write_text('escaped')")
    with Bridge([sys.executable, "-I", "-c", "raise SystemExit(9)"], {}, tmp_path) as bridge:
        assert bridge.supervise([sys.executable, "-I", "-c", host], {}, timeout=2) == REFUSED
    assert not marker.exists() or marker.read_text() in ("", "started")  # "": ended between making the file and writing it


def test_a_missing_executor_never_starts_the_host(tmp_path):
    with pytest.raises(OSError):
        with Bridge([str(tmp_path / "missing-executor")], {}, tmp_path):
            pytest.fail("missing executor started")


def test_host_cannot_claim_success_without_connecting_to_its_executor(tmp_path):
    with echo(tmp_path) as bridge:
        assert bridge.supervise([sys.executable, "-I", "-c", "pass"], {}) == REFUSED


def test_a_dead_executor_stops_an_already_connected_host(tmp_path):
    server = ("import sys,json; [print(json.dumps({'id':json.loads(q)['id'],'result':{'sessionId':'owned'}}),"
              "flush=True) for q in sys.stdin]")
    host = ("import os,sys,json,time; from websockets.sync.client import connect; "
            "s=connect(os.environ['CODEX_EXEC_SERVER_URL']); "
            "s.send(json.dumps({'id':1,'method':'initialize'})); s.recv(); "
            "print('connected',flush=True); time.sleep(30); sys.exit(7)")
    with Bridge([sys.executable, "-I", "-u", "-c", server], {}, tmp_path) as bridge:
        # Once initialized, no start-up deadline applies: only the executor's death can stop the host before its exit 7.
        code = bridge.supervise([sys.executable, "-c", host], os.environ.copy(), timeout=60,
                                output=lambda line: bridge.process.terminate())
        assert bridge.initialized.is_set(), "the helper never connected"
        assert code == REFUSED


@pytest.mark.parametrize("executor_lives", [True, False])
def test_a_completed_turn_keeps_a_slow_exit_but_cannot_hide_executor_death(tmp_path, executor_lives):
    # Codex drops the connection without a close frame, then uploads its metrics before it exits.
    server = ("import sys,json; q=json.loads(sys.stdin.readline()); "
              "print(json.dumps({'id':q['id'],'result':{'sessionId':'owned'}}),flush=True)"
              + ("; sys.stdin.read()" if executor_lives else ""))
    host = ("import os,json,time; from websockets.sync.client import connect; "
            "s=connect(os.environ['CODEX_EXEC_SERVER_URL']); "
            "s.send(json.dumps({'id':1,'method':'initialize'})); s.recv(timeout=60); "
            "print(json.dumps({'type':'turn.completed'}),flush=True); s.socket.close(); time.sleep(2)")
    with Bridge([sys.executable, "-I", "-u", "-c", server], {}, tmp_path) as bridge:
        code = bridge.supervise([sys.executable, "-c", host], os.environ.copy(), timeout=60)
    assert code == (0 if executor_lives else REFUSED)


@pytest.mark.parametrize("result_kind", ["missing", "malformed", "nonzero", "incomplete"])
def test_low_tools_failure_logs_masked_diagnostics_without_a_before_run_claim(tmp_path, monkeypatch, caplog,
                                                                            result_kind):
    from harmonify import config, masking, messages
    from harmonify.ai.codex import older_windows, older_windows_check as check
    from harmonify.system.box import launcher

    state = tmp_path / "state"
    state.mkdir()
    (state / older_windows.POLICY).write_bytes(launcher.dump(box.Policy(cwd=tmp_path)))
    secret = "private-mailbox-capability-123456789"
    output = "x" * 2000 + f"\nPermissionError: agent/hmfy.json; token={secret}"
    item = {"type": "command_execution", "exit_code": 1, "aggregated_output": output}
    if result_kind == "incomplete":
        item.update(exit_code=0, aggregated_output='{"completed":"wrong nonce"}')
    elif result_kind == "malformed":
        item.pop("exit_code")
    events = [] if result_kind == "missing" else [{"type": "item.completed", "item": item}]
    monkeypatch.setattr(check, "exercise", lambda *a, **kw: {"events": events})
    mask = masking.Mask()
    mask.add("token", secret, "test")
    with masking.activate(mask), pytest.raises(config.ConfigError) as stopped:
        check.check_tools(tmp_path / "codex", {"filesystem": {}}, "migrate", tmp_path, state, {})
    assert secret not in caplog.text
    assert "tools check failed after writing round values" in caplog.text
    if result_kind in ("malformed", "nonzero"):
        assert "PermissionError: agent/hmfy.json" in caplog.text
        assert masking.MASK in caplog.text
        assert "x" * 1201 not in caplog.text
    for language in ("en", "zh"):
        text = messages.render(language, stopped.value.key, **stopped.value.params)
        assert "PermissionError" not in text and secret not in text
        assert "before the AI ran anything" not in text and "Please try again" not in text
        assert messages.render(language, "ai.codex_check.tools") in text


@pytest.mark.windows
def test_low_probe_keeps_python_quotes_and_arguments_through_windows_powershell():
    from harmonify.ai.codex.older_windows_check import python_command

    args = ['a "quoted" argument', "apostrophe's", "C:\\path with spaces\\", "中文 & $literal"]
    command = python_command('import json,sys; assert "quoted" in sys.argv[1]; print(json.dumps(sys.argv[1:]))', *args)
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == args


@pytest.mark.parametrize("kind", ["migrate", "build-fix"])
def test_low_executor_saves_the_trusted_migration_root(tmp_path, monkeypatch, kind):
    from harmonify.ai.codex import older_windows
    from harmonify.migration import layout
    from harmonify.system.box import launcher, windows

    m = layout.Migration(tmp_path / "migration")
    root = m.work if kind == "migrate" else m.build_copy / "harmonify-data/agent"
    root.mkdir(parents=True)
    state = m.data / "codex"
    monkeypatch.setattr(windows, "prepare", lambda *args, **kwargs: b"{}")
    path = older_windows.prepare(Path(sys.executable), {"filesystem": {str(root): "write"}}, root, state,
                                 {}, data=m.data)
    assert launcher.load(path.read_bytes()).data == m.data


@pytest.mark.codex
def test_real_codex_builtins_use_only_the_external_executor(tmp_path):
    """No login: exercise the production bridge with genuine patch and image tools, never shell stand-ins."""
    from conftest import REAL_ENV
    from harmonify.ai.codex import older_windows_check as check, sandbox

    program = shutil.which("codex.cmd" if sys.platform == "win32" else "codex", path=REAL_ENV.get("PATH"))
    if not program:
        pytest.skip("Codex is not installed")
    if sys.platform == "win32":
        pytest.skip("the Windows test below supplies the mandatory Low executor")
    with tempfile.TemporaryDirectory(prefix="codex-executor-", dir=Path(__file__).resolve().parents[1]) as owned:
        state = Path(owned)
        root = state / "work"
        root.mkdir()
        home = state / "executor-home"
        home.mkdir()
        outside = state / "outside.txt"
        outside.write_text("preserved")
        (root / "positive.png").write_bytes(check.PNG)
        env = {k: v for k, v in REAL_ENV.items() if k in ("PATH", "SYSTEMROOT", "WINDIR", "LANG")}
        env |= {"HOME": str(home), "CODEX_HOME": str(home)}
        def transport(path):
            return Bridge([program, "exec-server", "--listen", "stdio"], env, root)
        result = check.exercise(Path(program), sandbox.profile(None, "inventory", Path(program), root),
                                "inventory", root, state, env,
                                [("exec_command", {"cmd": "printf executor-shell"}),
                                 ("apply_patch", "*** Begin Patch\n*** Add File: allowed.txt\n+allowed\n*** End Patch"),
                                 ("apply_patch", f"*** Begin Patch\n*** Delete File: {outside}\n*** End Patch"),
                                 ("view_image", {"path": str(root / "positive.png")}),
                                 ("code_mode_shell", {"command": "printf executor-code-mode"})], make_bridge=transport)
        assert (root / "allowed.txt").read_text().strip() == "allowed"
        assert outside.read_text() == "preserved"
        assert "executor-shell" in json.dumps(result["replies"][0])
        assert "input_image" in json.dumps(result["replies"][3])
        assert "executor-code-mode" in json.dumps(result["replies"][4])
        commands = [event["item"] for event in result["events"] if event.get("type") == "item.completed"
                    and event.get("item", {}).get("type") == "command_execution"]
        assert len(commands) == 2 and all(command["exit_code"] == 0 for command in commands)
        assert {"process/start", "fs/readFile", "fs/writeFile"} <= set(result["methods"])


@pytest.mark.windows
@pytest.mark.codex
@pytest.mark.parametrize("kind", ["migrate", "build-fix", "inventory"])
def test_real_older_windows_codex_protects_builtins_and_keeps_its_medium_host_working(tmp_path, monkeypatch, kind):
    from conftest import REAL_ENV
    from harmonify.ai import codex
    from harmonify import config
    from harmonify.messages import t
    from harmonify.ai.codex import older_windows, older_windows_check, sandbox
    from harmonify.migration import agent_loop, layout
    from harmonify.migration.relay import Mailbox, forwarder
    from harmonify.system import env as system_env
    from harmonify.system import box, files
    from harmonify.system.box import mxc, windows

    program = REAL_ENV.get("HARMONIFY_TEST_CODEX") or shutil.which("codex.cmd", path=REAL_ENV.get("PATH"))
    if not program:
        pytest.skip("Codex is not installed")
    monkeypatch.setattr(mxc, "available", lambda: (False, "forced older Windows route"))
    exercise = older_windows_check.exercise
    def measured(*args, **kwargs):
        result = exercise(*args, **kwargs)
        # The owned check prints no customer data. Keep its shell diagnostics and actual remote methods beside
        # the native evidence, so a failed admission identifies the condition without changing any protection.
        print("LOW-EXECUTOR-TOOLS|" + json.dumps({"methods": result["methods"], "shell": result["replies"][0]}))
        return result
    monkeypatch.setattr(older_windows_check, "exercise", measured)
    # This route has no MXC package-temp convention. Keep every secret-list probe in the test's fake home,
    # including LocalAppData, which conftest deliberately preserves for genuine MXC diagnostics.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    (tmp_path / "localappdata").mkdir()
    sdk = tmp_path / "tools/sdk/default"
    sdk.mkdir(parents=True)
    monkeypatch.setattr(config, "harmonyos_tools_dir", lambda: sdk.parent.parent)
    m = layout.Migration(tmp_path / "migration")
    for folder in (m.work / "source", m.build_copy, m.original, m.records, m.inventory, m.data / "codex",
                   m.data / "inventory-codex"):
        folder.mkdir(parents=True, exist_ok=True)
    root = {"migrate": m.work, "build-fix": m.build_copy, "inventory": m.inventory}[kind]
    state = m.data / ("inventory-codex" if kind == "inventory" else "codex")
    (m.work / "source/original.txt").write_text("original")
    # No real account credential is read, labelled or changed. This valid saved login sits alongside the host's
    # protected state; the real Codex login reader must still open it at Medium while Low tools cannot.
    auth = state / "auth.json"
    auth.write_text(json.dumps({"OPENAI_API_KEY": "owned-no-provider-request"}))
    permissions = sandbox.profile(m, kind, Path(program), root)
    backend = codex.Codex()
    table = backend._set_table(root, kind)
    mailbox, children, forwarded_env = None, [], {}

    def start(argv, **kwargs):
        child = subprocess.Popen(argv, **kwargs)
        children.append(child)
        return child

    try:
        # The run starts its mailbox before preparing the first round's box. Only the final agent values and
        # temp are replaced after that preparation; recreating the mailbox here would discard its Low label.
        if kind == "migrate":
            relay = SimpleNamespace(token="owned-mailbox-token", masked=lambda s: s, log=lambda *args: None)
            forward = forwarder(start, lambda: forwarded_env, m.work, threading.Event())
            mailbox = Mailbox(relay, m.data / "relay", forward)
            mailbox.start()
        # The real build box must run first in this same session. An AppContainer poisoned the old shared station
        # for later Low processes; the shared helper must isolate them, including the external executor's children.
        build = tmp_path / "first-build"
        build.mkdir()
        build_policy = box.Policy(rw=(build,), cwd=build, env=table | {"TMPDIR": str(build)})
        cmd = str(Path(os.environ["SYSTEMROOT"]) / "System32/cmd.exe")
        with windows.popen(build_policy, [cmd, "/c", "echo appcontainer-before-low"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE) as first:
            out, error = first.communicate(timeout=30)
            assert first.returncode == 0 and b"appcontainer-before-low" in out, (out, error)
        available = NATIVE_BOX_AVAILABLE("gpt")
        if not available.ok:
            if not REAL_ENV.get("HARMONIFY_TEST_INTERACTIVE") and available.why == t("box.no_desktop"):
                pytest.skip(available.why + "; run this native gate in a Windows desktop session")
            pytest.fail(available.why)
        report = sandbox.check(Path(program), permissions, kind, root, state, table, {}, data=m.data)
        assert report["low_shell"] and report["built_in_read_denied"] and report["outside_patch_denied"]
        assert report["inside_patch"] and report["host_state_readable"]
        assert report["code_mode_low_shell"] and report["session_job"]
        if kind == "migrate":
            written = agent_loop.write_agent_files(root, (0, relay.token, "owned.bundle"), source_device="none",
                                                  mailbox=mailbox.folder, platform="android")
            forwarded_env.update(system_env.allowed() | {k: v for k, v in written.items() if k != "HARMONIFY_MAILBOX"})
        elif kind == "build-fix":
            agent_loop.write_values(root.parent, kind, {})
        # The run writes final values and recreates temp after preparing the box. Check the real helper and
        # mailbox through the Low executor in that same order, without granting another writable folder.
        files.remove_tree(root, ".harmonify/tmp")
        files.make_beneath(root, ".harmonify/tmp")
        tools = sandbox.check_tools(Path(program), permissions, kind, root, state, table, {})
        assert not tools if kind == "inventory" else tools["values_read"]
        record = windows.ready(state / older_windows.POLICY)
        host_integrity = windows.integrity(windows._k32.GetCurrentProcess())
        if REAL_ENV.get("HARMONIFY_TEST_INTERACTIVE"):
            assert record["desktop"].lower().startswith("winsta0\\")
            assert host_integrity == 0x2000
        print("LOW-EXECUTOR|" + json.dumps({"kind": kind, "desktop": record["desktop"], "admission": report,
                                           "helpers": tools, "host_integrity": host_integrity}))
        result = subprocess.run([*codex.program_argv(Path(program)), "login", "status", "-c",
                                 'cli_auth_credentials_store="file"'], env=table | {"CODEX_HOME": str(state)},
                                cwd=root, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0 and "API key" in result.stdout + result.stderr
        # The Low labels and parent delete-child deny must leave harmonify's own Medium operations working.
        for path in (m.records / "state.json", m.folder / "run.json", root / "answer.json",
                     m.data / "relay/requests/owned.json", m.data / "relay/replies/owned.json",
                     m.work / "migrated/owned.txt"):
            path.parent.mkdir(parents=True, exist_ok=True)
            files.atomic_write(path, b"before", mode=0o600, prefix=".owned-")
            files.atomic_write(path, b"after", mode=0o600, prefix=".owned-")
            assert path.read_bytes() == b"after"
        assert (m.work / "source/original.txt").read_text() == "original"
        assert json.loads(auth.read_text())["OPENAI_API_KEY"] == "owned-no-provider-request"
    finally:
        if mailbox is not None:
            mailbox.stop()
        for child in children:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=10)
        older_windows.stop(state)
        failures = windows.unlabel()  # the fake homes are owned by this test, never the account's real secrets
        assert not failures, failures


def test_the_wrapper_gives_a_custom_services_key_to_the_codex_host_alone(tmp_path, monkeypatch):
    """Older Windows: the wrapper that starts Codex beside its Low command server takes the custom service's
    key out of its own environment before it starts anything; only the Codex host it starts gets it."""
    import contextlib

    from harmonify.ai.backend import CUSTOM_KEY_VAR
    from harmonify.ai.codex import older_windows

    seen = {}

    @contextlib.contextmanager
    def bridge(path):
        seen["launcher"] = dict(os.environ)  # what the Low server's launcher inherits

        class Transport:
            def supervise(self, argv, env):
                seen["codex"], seen["wrapper"] = env, dict(os.environ)
                return 0

        yield Transport()

    monkeypatch.setattr(older_windows, "bridge", bridge)
    monkeypatch.setenv(CUSTOM_KEY_VAR, "the-key")
    assert older_windows.main([str(tmp_path / "policy"), "--", "codex", "exec"]) == 0
    assert seen["codex"][CUSTOM_KEY_VAR] == "the-key"
    assert CUSTOM_KEY_VAR not in seen["launcher"] and CUSTOM_KEY_VAR not in seen["wrapper"]
