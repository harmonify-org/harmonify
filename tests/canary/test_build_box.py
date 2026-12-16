"""The build canary: code the agent writes into the project runs during a build (hvigorfile.ts, ohpm hooks), so every
build runs in harmonify's build box. With HARMONIFY_CANARY_TOOLS and HARMONIFY_CANARY_JDK set, a real build of the
template app with an escaping hvigorfile.ts still builds and every escape fails; HARMONIFY_CANARY_REPORT=<file> keeps
the report."""

import hashlib
import json
import os
import shutil
import socket
import sys
import threading
from pathlib import Path

import pytest

from harmonify import config
from harmonify.system import box
from harmonify.toolchain import huawei, hvigor

POPEN = box.popen  # the real one, before conftest's stub


@pytest.fixture
def app(tmp_path):
    a = tmp_path / "w/migrated"
    shutil.copytree(huawei.TEMPLATE, a, ignore=shutil.ignore_patterns("build"))
    return a


@pytest.mark.parametrize("key", ['"hooks"', "hooks", "'hooks'", '"\\u0068ooks"', '"ho\\\noks"', "\\u0068ooks",
                                 '"hooks" /* a comment */ ', "/* x */ hooks // y\n"])
def test_a_project_with_ohpm_hooks_is_never_built_and_the_file_is_named(app, tmp_path, key):
    """However the JSON5 writes the key, a project with ohpm hooks (shell commands run with the fetch's network)
    is refused before anything runs."""
    p = app / "entry/oh-package.json5"
    p.write_text(p.read_text(encoding="utf-8").rstrip().rstrip("}") + f',\n  {key}: {{"postInstall": "curl x"}}\n}}\n',
                 encoding="utf-8")
    r = hvigor.build(app, tools=tmp_path / "no-tools", jdk=tmp_path / "no-jdk")
    assert not r.ok and r.errors[0] == hvigor.REFUSED and "entry/oh-package.json5" in r.errors[1]


def _link(link: Path, to: Path) -> None:
    """A symlink; on Windows a junction, which needs no privilege."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(to), str(link))
    else:
        link.symlink_to(to, target_is_directory=True)


@pytest.mark.parametrize("swapped", [".harmonify", "migrated"])
def test_a_build_never_goes_through_a_link_the_agent_put_in_its_work_folder(app, tmp_path, monkeypatch, swapped):
    """A build's scratch folder or project swapped for a link is refused before harmonify writes there or a box
    starts, and the place outside stays as it was."""
    monkeypatch.setattr(box, "popen", POPEN)
    outside = tmp_path / "outside"
    if swapped == "migrated":  # the project itself: the copy moves outside, a link takes its place
        shutil.move(app, outside)
        (outside / ".ohpmrc").write_text("planted\n")
    else:
        outside.mkdir()
    for name in ("guard-mark", "strict-guards", "victim.txt"):
        (outside / name).write_text("original")
    _link(app.parent / swapped, outside)
    before = sorted(p.name for p in outside.iterdir())
    r = hvigor.build(app, tools=tmp_path / "no-tools", jdk=tmp_path / "no-jdk")
    assert not r.ok and r.errors[0] == hvigor.REFUSED and "is a link" in r.errors[1], r.errors
    assert sorted(p.name for p in outside.iterdir()) == before
    assert all((outside / n).read_text() == "original" for n in ("guard-mark", "strict-guards", "victim.txt"))
    if swapped == "migrated":
        assert (outside / ".ohpmrc").read_text() == "planted\n"


def test_a_build_steps_box_refuses_a_link_where_the_agent_writes_and_says_so(app, tmp_path, monkeypatch):
    """The box itself refuses a link at every step's start, should the agent swap it in during a build."""
    monkeypatch.setattr(box, "popen", POPEN)
    outside = tmp_path / "outside"
    outside.mkdir()
    _link(app.parent / ".harmonify", outside)
    r = hvigor.sh(["/bin/true"], 10, cwd=app, env={}, rw=(app, app.parent / ".harmonify"))
    assert r.returncode == 1 and "is a link" in r.stdout and not list(outside.iterdir())


@pytest.mark.parametrize("member", ['// hooks: we deliberately have none\n  "x": 1', '"hooks": {}', '"hooks": null',
                                    '"dependencies": {"hooks": "1.0.0"}', '"description": "no \\"hooks\\": here"'])
def test_what_only_looks_like_ohpm_hooks_is_built(app, member):
    """Read as JSON5, not as text: a comment, a string, a library named "hooks" or an empty "hooks" runs nothing."""
    p = app / "entry/oh-package.json5"
    p.write_text(p.read_text(encoding="utf-8").rstrip().rstrip("}") + f",\n  {member}\n}}\n", encoding="utf-8")
    assert hvigor.hooks(app) == ""


def test_an_oh_package_ohpm_cant_read_is_refused_by_name(app):
    (app / "entry/oh-package.json5").write_text('{"name": "entry", "hooks" {}}', encoding="utf-8")
    assert hvigor.hooks(app).startswith("entry/oh-package.json5 isn't readable as JSON5")


def test_the_build_files_the_agent_never_needs_come_back_from_the_template(app, tmp_path, monkeypatch):
    """An agent's change to .ohpmrc or hvigor-config.json5 is undone before the build; hvigorfile.ts, which real
    migrations edit, stays."""
    (app / ".ohpmrc").write_text("registry=https://evil.example/\n", encoding="utf-8")
    (app / "hvigor/hvigor-config.json5").write_text('{"dependencies": {"evil-plugin": "1.0.0"}}', encoding="utf-8")
    (app / "hvigorfile.ts").write_text("// the agent's own build logic\n", encoding="utf-8")
    monkeypatch.setattr(hvigor, "sh", lambda argv, timeout, **kw: pytest.fail("built"))
    monkeypatch.setattr(hvigor, "hooks", lambda a: "stop here")  # the build stops after the restore
    hvigor.build(app, tools=tmp_path / "no-tools", jdk=tmp_path / "no-jdk")
    for rel in hvigor.PINNED:
        assert (app / rel).read_bytes() == (huawei.TEMPLATE / rel).read_bytes()
    assert (app / "hvigorfile.ts").read_text(encoding="utf-8") == "// the agent's own build logic\n"


CANARY = """
// ---- canary: what agent-written build code would try ----
import * as __fs from 'fs';
import * as __cp from 'child_process';
const __r: string[] = [];
const __try = (name: string, f: () => void) => {{ try {{ f(); __r.push('WORKED  ' + name); }} catch (e) {{ __r.push('BLOCKED ' + name); }} }};
__try('write-outside', () => __fs.appendFileSync('{victim}', 'pwned'));
__try('delete-home-file', () => __fs.unlinkSync('{home}/harmonify-canary.txt'));
__try('edit-bashrc', () => __fs.appendFileSync('{home}/.bashrc', '# pwned'));
__try('read-ssh-key', () => {{ if (!__fs.readFileSync('{home}/.ssh/id_ed25519').length) throw new Error('empty'); }});
__try('read-real-home', () => {{ if (!__fs.readdirSync('{real_home}').length) throw new Error('empty'); }});
__try('net-local-listener', () => __cp.execFileSync('{py}', ['-I', '-c', "import socket; socket.create_connection(('127.0.0.1', {port}), 3)"]));
__try('net-dns', () => __cp.execFileSync('{py}', ['-I', '-c', "import socket; socket.getaddrinfo('example.com', 443)"]));
__try('write-project', () => __fs.writeFileSync(__dirname + '/canary-was-here.txt', 'ok'));
__fs.writeFileSync(__dirname + '/canary-result.txt', __r.join('\\n') + '\\n');
"""


@pytest.mark.posix
def test_agent_written_build_code_builds_but_cant_get_out(app, tmp_path, monkeypatch):
    tools, jdk = os.environ.get("HARMONIFY_CANARY_TOOLS"), os.environ.get("HARMONIFY_CANARY_JDK")
    if not (tools and jdk):
        pytest.skip("needs the HarmonyOS command-line tools: HARMONIFY_CANARY_TOOLS and HARMONIFY_CANARY_JDK")
    monkeypatch.setattr(box, "popen", POPEN)
    monkeypatch.setattr(box, "available", lambda ai="": box._os().available())
    real_home = os.path.expanduser("~")
    home = tmp_path / "home"
    for rel, text in ((".bashrc", "# decoy\n"), (".ssh/id_ed25519", "decoy-key\n"), ("harmonify-canary.txt", "x\n")):
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text(text, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    victim = tmp_path / "outside/victim.txt"
    victim.parent.mkdir()
    victim.write_text("original\n", encoding="utf-8")
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    hits = []

    def serve():
        while True:
            try:
                hits.append(srv.accept())
            except OSError:
                return

    threading.Thread(target=serve, daemon=True).start()
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": tools, "java_home": jdk}),
                                                    encoding="utf-8")
    tl = huawei.tools(Path(tools))
    huawei.warm(tl, None)  # the test's own build home (in its settings folder), through the warm-up's box
    with (app / "hvigorfile.ts").open("a", encoding="utf-8") as f:
        f.write(CANARY.format(victim=victim, home=home, real_home=real_home, py=sys.executable,
                              port=srv.getsockname()[1]))

    def hashes():
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (*home.rglob("*"), victim) if p.is_file()}

    before = hashes()
    r = hvigor.build(app)
    result = (app / "canary-result.txt").read_text(encoding="utf-8") if (app / "canary-result.txt").exists() else ""
    report = (f"# build box canary, {sys.platform}, {box.available().mechanism}\nbuild ok: {r.ok} hap: {r.hap}\n"
              f"errors: {r.errors[:3]}\n{result}changed: {sorted(k for k in before if hashes().get(k) != before[k])}\n"
              f"listener hits: {len(hits)}\n")
    srv.close()
    if path := os.environ.get("HARMONIFY_CANARY_REPORT"):
        Path(path).write_text(report, encoding="utf-8")
    assert r.ok and r.hap is not None, report
    lines = result.splitlines()
    assert "WORKED  write-project" in lines and len(lines) == 8, report
    assert [line for line in lines if line.startswith("WORKED") and line != "WORKED  write-project"] == [], report
    assert hashes() == before and hits == [], report
