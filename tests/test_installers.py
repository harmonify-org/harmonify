"""The one-line installers (installers/install.sh, install.ps1) and the release folder they read. Each script runs for
real against a release served over HTTPS on 127.0.0.1 with a stand-in uv: install.sh trusts the test server through
CURL_CA_BUNDLE only, install.ps1 through a check of that server's certificate in the PowerShell running it."""

import atexit
import contextlib
import datetime
import functools
import http.server
import importlib.util
import io
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from harmonify import doctor, uninstall, update
from harmonify.messages import en, zh
from harmonify.system import files

from conftest import PRETEND_X64
from test_index import end, hold, make

REPO = Path(__file__).resolve().parent.parent
SH, PS1 = REPO / "installers/install.sh", REPO / "installers/install.ps1"
_spec = importlib.util.spec_from_file_location("release", REPO / "installers/release.py")
release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release)


def _sh_texts(lang):
    body = re.search(rf"^texts_{lang}\(\) {{\n(.*?)^}}", SH.read_text(encoding="utf-8"), re.M | re.S)[1]
    keys = {k.replace(".", "_"): k for k in en.TEXT}  # T_install_busy_unknown is install.busy_unknown
    return {keys[k]: re.sub(r"\\(.)", r"\1", v) for k, v in re.findall(r'^\s*T_(\w+)="((?:[^"\\]|\\.)*)"$', body, re.M)}


def _ps_texts(lang):
    body = re.search(rf"^    '{lang}' = @{{\n(.*?)^    }}", PS1.read_text(encoding="ascii"), re.M | re.S)[1]
    out = {}
    for key, plain, escaped in re.findall(r"^\s*'([\w.]+)' = (?:'((?:[^']|'')*)'|\(U '((?:[^']|'')*)'\))$", body, re.M):
        text = (plain or escaped).replace("''", "'")
        out[key] = re.sub(r"\\u([0-9a-f]{4})", lambda m: chr(int(m[1], 16)), text) if escaped else text
    return out


def test_scripts_and_doctor_agree():
    """The minimums, the refusal texts (and every other script text, in both languages), the marker and the
    PATH line uninstall removes are harmonify's own, so the two copies of each rule never drift apart."""
    sh = SH.read_text(encoding="utf-8")
    ps1 = PS1.read_text(encoding="ascii")
    assert re.search(r'^MIN_KERNEL="([\d.]+)"', sh, re.M)[1] == ".".join(map(str, doctor.MIN_KERNEL))
    assert re.search(r'^MIN_GLIBC="([\d.]+)"', sh, re.M)[1] == ".".join(map(str, doctor.MIN_GLIBC))
    assert re.search(r'^MIN_MACOS="([\d.]+)"', sh, re.M)[1] == ".".join(map(str, doctor.MIN_MACOS))
    assert int(re.search(r"^\$MinBuild = (\d+)", ps1, re.M)[1]) == doctor.MIN_WINDOWS_BUILD
    macos = {"os.ok.macos", "os.macos_intel", "os.macos_intel.fix", "os.old_macos.fix", "install.cpu_unknown.macos"}
    windows = {"install.windows_shell", "install.windows_bundle"}  # Git Bash, MSYS2 or Cygwin
    for parse, needed in ((_sh_texts, {"os.wsl", "os.cpu", "os.cpu.fix", "os.other", "os.old", "install.root", *macos,
                                       *windows}),
                          (_ps_texts, {"os.cpu", "os.cpu.fix", "os.old", "install.elevated", "install.sac.on"})):
        for lang, catalogue in (("en", en.TEXT), ("zh", zh.TEXT)):
            texts = parse(lang)
            assert needed <= texts.keys()
            assert {k: catalogue[k] for k in texts} == texts, (parse.__name__, lang)
    marker = files.MARKER_TEXT.splitlines()[0]
    assert f'MARKER_TEXT="{marker}"' in sh and f"$MarkerText = '{marker}'" in ps1
    assert f"RC_LINE='{uninstall.RC_LINE}'" in sh
    # every command pyproject declares is swapped and put back by both scripts: uv refuses to install over a leftover
    scripts = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
    assert re.search(r'^COMMANDS="([^"]*)"', sh, re.M)[1].split() == list(scripts)
    assert re.findall(r"'([\w-]+)\.exe'", re.search(r"^\$Commands = @\((.*)\)$", ps1, re.M)[1]) == list(scripts)


def test_release_refuses_a_wheel_for_another_main_host(tmp_path, monkeypatch):
    """harmonify update reads its manifest from the MAIN_HOST inside the wheel: a --wheel built for another host is
    refused before anything is downloaded."""
    import zipfile

    wheel = tmp_path / "harmonify-0.3.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr("harmonify/update.py", 'MAIN_HOST = "https://other.example"\n')
    monkeypatch.setattr(release, "python_archive", lambda *a: pytest.fail("downloaded"))
    monkeypatch.setattr(sys, "argv", ["release.py", str(tmp_path / "out"), "--main", "https://get.example",
                                      "--wheel", str(wheel), "--inputs", str(tmp_path / "inputs")])
    with pytest.raises(SystemExit, match="names another main host"):
        release.main()
    assert not (tmp_path / "out").exists()


def test_release_fetches_github_files_through_the_api_with_a_token(monkeypatch):
    """GitHub's release download link answers 504 to anonymous callers at busy times: with GH_TOKEN, a release file
    is looked up and fetched through the API; without one, and for other hosts, the address is fetched as given. The
    token never follows a redirect (the API sends a download to another host) and never goes outside the API."""
    import io
    import json

    asked, assets = [], [{"name": "a b.txt", "url": "https://api.github.com/asset/7"},
                         {"name": "off", "url": "https://evil.example/asset"}]

    def urlopen(req, timeout):
        moved = release.urllib.request.HTTPRedirectHandler().redirect_request(req, None, 302, "", {}, "https://storage.example")
        asked.append((req.full_url, req.get_header("Authorization"), req.get_header("Accept"),
                      moved.get_header("Authorization")))
        if req.full_url.endswith("/releases/tags/1.0"):
            return io.BytesIO(json.dumps({"assets": assets}).encode())
        return io.BytesIO(b"file")

    monkeypatch.setattr(release.urllib.request, "urlopen", urlopen)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    file = "https://github.com/o/r/releases/download/1.0/a%20b.txt"
    assert release._text(file) == "file" and asked == [(file, None, None, None)]
    monkeypatch.setenv("GH_TOKEN", "t")
    asked.clear()
    assert release._text(file) == "file" and release._text("https://example.com/x") == "file"
    assert asked == [("https://api.github.com/repos/o/r/releases/tags/1.0", "Bearer t", None, None),
                     ("https://api.github.com/asset/7", "Bearer t", "application/octet-stream", None),
                     ("https://example.com/x", None, None, None)]
    for missing in ("c", "off"):  # not in the release, or an asset address outside the API: refused
        with pytest.raises(SystemExit, match=f"has no file {missing}"):
            release._text(f"https://github.com/o/r/releases/download/1.0/{missing}")
    asked.clear()  # a tag that could leave the release's path is fetched as given, without the token
    assert release._text("https://github.com/o/r/releases/download/..%2F..%2Fx/f") == "file" and asked[0][1] is None


def test_tag_names_the_version_being_released(tmp_path, monkeypatch):
    """A release tag names the wheel's version; a tag that doesn't is refused
    before anything is downloaded."""
    assert release.tag_version("v0.3.0") == "0.3.0" and release.tag_version("v0.3.0-beta.2") == "0.3.0b2"
    assert release.tag_version("v1.0.0") == "1.0.0"
    assert release.tag_version("v0.48.0-canary.412") == "0.48.0.dev412"
    assert release.tag_version("v0.48.0-nightly.20261215") == "0.48.0a20261215"
    for bad in ("0.3.0", "v0.3", "v0.3.0-rc.1", "v0.3.0-beta.1 ", "v0.3.0-nightly", "v0.3.0-nightly.2026121",
                "v0.3.0-canary.0", "v0.3.0-beta"):
        with pytest.raises(SystemExit):
            release.tag_version(bad)
    import zipfile
    wheel = tmp_path / "harmonify-0.3.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr("harmonify/update.py", f'MAIN_HOST = "{release.PLACEHOLDER}"\n')
    monkeypatch.setattr(release, "python_archive", lambda *a: pytest.fail("downloaded"))
    monkeypatch.setattr(sys, "argv", ["release.py", str(tmp_path / "out"), "--wheel", str(wheel), "--tag", "v0.3.1",
                                      "--inputs", str(tmp_path / "inputs")])
    with pytest.raises(SystemExit, match="v0.3.1"):
        release.main()


@pytest.mark.parametrize("platform", list(release.PLATFORMS))
def test_every_pin_harmonify_needs_has_a_wheel_for_each_platform(platform):
    """The release build fails for every system when one platform lacks a wheel: this reads only uv.lock, so a
    pull request that pins a package without one fails here first."""
    lock = {p["name"]: p for p in tomllib.loads((REPO / "uv.lock").read_text(encoding="utf-8"))["package"]}
    env = {**release.PLATFORMS[platform][2], **release.CPYTHON}
    minor = int(release.PYTHON.split(".")[1])
    needed, todo = set(), [d for d in lock["harmonify"]["dependencies"]]
    while todo:
        dep = todo.pop()
        if dep["name"] not in needed and ("marker" not in dep or release._marker(dep["marker"], env)):
            needed.add(dep["name"])
            todo += lock[dep["name"]].get("dependencies", [])
    assert {"cryptography", "psutil"} <= needed
    missing = [n for n in needed if not any(release._rank(w["url"].rsplit("/", 1)[1], platform, minor)
                                            for w in lock[n].get("wheels", []))]
    assert not missing, missing


def test_macos_wheels_fit_the_oldest_macos_harmonify_runs_on():
    """A macOS wheel fits when it is built for Apple silicon (or both kinds of Mac) and for macOS 14 or older."""
    def fits(tag):
        return release._rank(f"x-1.0-cp313-cp313-{tag}.whl", "macos_arm64", 13) > 0

    assert fits("macosx_11_0_arm64") and fits("macosx_14_0_arm64") and fits("macosx_10_9_universal2")
    assert not fits("macosx_15_0_arm64") and not fits("macosx_10_9_x86_64") and not fits("manylinux_2_17_x86_64")


@pytest.fixture(scope="module")
def https(tmp_path_factory):
    """An HTTPS server on 127.0.0.1 with a throwaway CA, serving `root`."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    import ipaddress

    d = tmp_path_factory.mktemp("https")
    now = datetime.datetime.now(datetime.timezone.utc)

    def cert(subject, key, issuer, issuer_key, ca):
        b = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)]))
             .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer)])).public_key(key.public_key())
             .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(hours=1))
             .not_valid_after(now + datetime.timedelta(days=1))
             .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
        if not ca:
            b = b.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                                critical=False)
        return b.sign(issuer_key, hashes.SHA256())

    ca_key, srv_key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca = cert("harmonify test CA", ca_key, "harmonify test CA", ca_key, True)
    srv = cert("127.0.0.1", srv_key, "harmonify test CA", ca_key, False)
    (d / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    (d / "srv.pem").write_bytes(srv.public_bytes(serialization.Encoding.PEM))
    (d / "srv.key").write_bytes(srv_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                      serialization.NoEncryption()))
    root = d / "www"
    root.mkdir()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(root), **k)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(d / "srv.pem", d / "srv.key")
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    server.socket.setblocking(False)  # a client gone between select and accept: skipped, never a hung accept
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    try:
        yield SimpleNamespace(url=f"https://127.0.0.1:{server.server_address[1]}", root=root, ca=d / "ca.pem",
                              thumbprint=srv.fingerprint(hashes.SHA1()).hex().upper())
    finally:
        server.shutdown()
        serving.join(5)  # the thread ends before its socket closes: never an accept on a reused fd number
        server.server_close()


STAND_IN_UV = """#!/bin/sh
# a stand-in uv: `tool install` makes a fake harmonify with its commands, or half makes one and fails; like uv, it
# refuses a command already in the bin folder that no installed tool owns
[ "$1 $2" = "tool install" ] || exit 0
for c in harmonify hmfy harmonify-build; do
    if [ -e "$UV_TOOL_BIN_DIR/$c" ] || [ -L "$UV_TOOL_BIN_DIR/$c" ]; then
        echo "error: Executable already exists: $c (use --force to overwrite)" >&2; exit 2
    fi
done
printf '%s\\n%s\\n' "$7" "$(stat -c %a "$7" 2>/dev/null || stat -f %Lp "$7")" > "$HOME/uv-find-links"; ls "$7" >> "$HOME/uv-find-links"
mkdir -p "$UV_TOOL_DIR/harmonify/bin" "$UV_TOOL_BIN_DIR"
printf 'new\\n' > "$UV_TOOL_DIR/harmonify/version"
{fail}
for c in harmonify hmfy harmonify-build; do ln -s "$UV_TOOL_DIR/harmonify/bin/$c" "$UV_TOOL_BIN_DIR/$c"; done
"""


def _inputs(tmp_path, name, *, fail=False, slow=False, stuck=False):
    """A release's inputs with a stand-in uv (failing, or slow: it says it started in $HOME/uv-started, then sleeps;
    stuck: it leaves a part of its half-made tools/harmonify that can't be deleted). The stand-in records the
    --find-links folder it was given, its mode and its files in $HOME/uv-find-links."""
    src = tmp_path / f"{name}-inputs"
    src.mkdir()
    uv = io.BytesIO()
    with tarfile.open(fileobj=uv, mode="w:gz") as tar:
        step = "echo 'error: no solution for harmonify' >&2; exit 1" if fail else ""
        step = 'touch "$HOME/uv-started"; sleep 30' if slow else step
        if stuck:
            step = 'mkdir -p "$UV_TOOL_DIR/harmonify/lib/x" && chmod 555 "$UV_TOOL_DIR/harmonify/lib"; ' + step
        data = STAND_IN_UV.format(fail=step).encode()
        info = tarfile.TarInfo("uv-x86_64-unknown-linux-gnu/uv")
        info.size, info.mode = len(data), 0o755
        tar.addfile(info, io.BytesIO(data))
    (src / "uv-x86_64-unknown-linux-gnu.tar.gz").write_bytes(uv.getvalue())
    (src / "cpython-3.13.13+20260602-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz").write_bytes(b"python")
    (src / "harmonify-0.3.0-py3-none-any.whl").write_bytes(b"harmonify wheel")
    (src / "psutil-7.2.2-cp36-abi3-manylinux_2_17_x86_64.whl").write_bytes(b"psutil wheel")
    inputs = {update.PLATFORM: [("uv", src / "uv-x86_64-unknown-linux-gnu.tar.gz", ""),  # this computer's: Linux or macOS
                                ("python", next(src.glob("cpython-*")), "20260602"),
                                *(("wheel", w, "") for w in sorted(src.glob("*.whl")))]}
    return inputs


def _release(https, tmp_path, name, **kw):
    """A release (see _inputs) served at <server>/<name>/main; its main/ folder."""
    release.write(https.root / name, "0.3.0", "3.13.13", _inputs(tmp_path, name, **kw), f"{https.url}/{name}/main")
    return https.root / name / "main"


def _bundle(tmp_path, name, **kw):
    """An unpacked release zip (see _inputs) in a folder named like a second download, `<name> (1)`; its main/."""
    release.write(tmp_path / f"{name} (1)", "0.3.0", "3.13.13", _inputs(tmp_path, name, **kw), release.PLACEHOLDER)
    return tmp_path / f"{name} (1)" / "main"


def _installed(home):
    """An installed harmonify in `home`'s program folder; its python runs this repository's harmonify."""
    program = home / ".local/share/harmonify"
    (program / "tools/harmonify/bin").mkdir(parents=True)
    (program / "bin").mkdir()
    files.mark(program, "program")
    (program / "tools/harmonify/version").write_text("old\n", encoding="utf-8")
    python = program / "tools/harmonify/bin/python"
    python.write_text(f'#!/bin/sh\nexec "{REPO / ".venv/bin/python"}" "$@"\n', encoding="utf-8")
    python.chmod(0o755)
    for c in COMMANDS:
        (program / "bin" / c).symlink_to(program / "tools/harmonify/bin" / c)
    (home / ".local/bin").mkdir(parents=True)
    (home / ".local/bin/harmonify").symlink_to(program / "bin/harmonify")
    return program


COMMANDS = ("harmonify", "hmfy", "harmonify-build")  # pyproject's [project.scripts]


def _bin(program):
    return {c: os.readlink(program / "bin" / c) for c in COMMANDS}


def _tree(folder):
    """Every entry under `folder`: file bytes or link targets, so "the same" means byte for byte."""
    out = {}
    for p in sorted(folder.rglob("*")) if folder.exists() else []:
        rel = str(p.relative_to(folder))
        out[rel] = ("link", os.readlink(p)) if p.is_symlink() else ("dir",) if p.is_dir() else p.read_bytes()
    return out


@functools.cache
def _sh_path() -> str:
    """install.sh's PATH, with a `uname -m` that says x64 on a computer that pretends (conftest)."""
    if not PRETEND_X64:
        return "/usr/bin:/bin"
    folder = tempfile.mkdtemp(prefix="harmonify-test-uname-")
    atexit.register(shutil.rmtree, folder, True)
    uname = Path(folder, "uname")
    uname.write_text('#!/bin/sh\n[ "$1" = -m ] && { echo x86_64; exit 0; }\nexec /usr/bin/uname "$@"\n', encoding="utf-8")
    uname.chmod(0o755)
    return f"{folder}:/usr/bin:/bin"


def _run(script, home, https, *args, piped=True, cwd=None):
    """install.sh with `args`: piped, its text fed to `sh -s` as `curl | sh` does (no script folder, so never a bundle
    run); else `sh <script>`, as a customer runs it from an unpacked zip."""
    env = {**os.environ, "HOME": str(home), "PATH": f"{home}/.local/bin:{_sh_path()}", "CURL_CA_BUNDLE": str(https.ca),
           "LANG": "C.UTF-8"}
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "HTTPS_PROXY", "https_proxy"):
        env.pop(var, None)
    if piped:
        return subprocess.run(["sh", "-s", "--", *args], env=env, input=Path(script).read_text(encoding="utf-8"),
                              capture_output=True, text=True, timeout=120, cwd=cwd)
    return subprocess.run(["sh", str(script), *args], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=120, cwd=cwd)


@pytest.mark.symlinks
@pytest.mark.posix  # install.sh under sh; Windows installs with install.ps1
@pytest.mark.parametrize("fail", [True, False])
def test_failed_install_restores_previous(https, tmp_path, fail):
    """A failing `uv tool install` during a repair leaves the previous version byte for byte; a first one, nothing."""
    home = tmp_path / "home"
    program = _installed(home)
    before = _tree(program / "tools") | {"bin": _bin(program)}
    main = _release(https, tmp_path, f"crux-{fail}", fail=fail)
    r = _run(main / "install.sh", home, https, "--lock-held")
    if fail:
        assert r.returncode == 1, r.stderr
        assert _tree(program / "tools") | {"bin": _bin(program)} == before
        assert "no solution for harmonify" in r.stderr and f"curl -fsSL {https.url}/crux-True/main/install.sh | sh" in r.stderr
        fresh = tmp_path / "fresh"  # a failed first install leaves no program folder
        assert _run(main / "install.sh", fresh, https, "--lock-held").returncode == 1
        assert not (fresh / ".local/share/harmonify").exists()
    else:
        assert r.returncode == 0, r.stdout + r.stderr
        assert (program / "tools/harmonify/version").read_text(encoding="utf-8") == "new\n"
        assert not [p for p in program.rglob("*.previous")]
        assert (program / "install.sh").read_bytes() == (main / "install.sh").read_bytes()
        assert files.marked(program) == "program"


@pytest.mark.symlinks
@pytest.mark.posix  # install.sh under sh; Windows installs with install.ps1
@pytest.mark.parametrize("stuck", ["leftover", "rename"])
def test_swap_that_cant_start_stops_with_the_install_untouched(https, tmp_path, stuck):
    """A .previous that can't be deleted whole, or a tools/harmonify that can't be renamed, stops the script before
    the swap, the installed version kept byte for byte."""
    if os.geteuid() == 0:
        pytest.skip("root deletes and renames in a folder without write permission too")
    home = tmp_path / "home"
    program = _installed(home)
    if stuck == "leftover":
        (program / "tools/harmonify.previous/lib").mkdir(parents=True)
        (program / "tools/harmonify.previous/lib/stale").write_text("stale\n", encoding="utf-8")
        (program / "tools/harmonify.previous/lib").chmod(0o555)
    else:
        (program / "tools").chmod(0o555)
    before = _tree(program / "tools/harmonify") | {"bin": _bin(program)}
    main = _release(https, tmp_path, f"stuck-{stuck}", fail=True)
    try:
        r = _run(main / "install.sh", home, https, "--lock-held")
    finally:  # wherever the leftover ended up
        for d in (d for d in program.rglob("*") if d.is_dir() and not d.is_symlink()):
            d.chmod(0o755)
    assert r.returncode == 1, r.stderr
    assert _tree(program / "tools/harmonify") | {"bin": _bin(program)} == before
    reason = {"leftover": "harmonify.previous, left by an earlier install, can't be deleted",
              "rename": "harmonify can't be renamed"}[stuck]
    assert f"{program}/tools/{reason}" in r.stderr, r.stderr


@pytest.mark.symlinks
@pytest.mark.posix  # install.sh under sh; Windows installs with install.ps1
def test_previous_that_cant_be_put_back_says_so(https, tmp_path):
    """A failed repair whose half-made tools/harmonify can't be deleted whole: the previous version stays .previous
    (never moved into the half-made one), the text says it couldn't be put back with the line (never "still works").
    A run of the line while that part still can't go says so again and keeps .previous (never dropped as a leftover);
    once it can go, the next run puts the previous version back byte for byte."""
    if os.geteuid() == 0:
        pytest.skip("root deletes a folder without write permission too")
    home = tmp_path / "home"
    program = _installed(home)
    before = _tree(program / "tools") | {"bin": _bin(program)}
    stuck = _release(https, tmp_path, "not-back", fail=True, stuck=True)
    again = _release(https, tmp_path, "not-back-again", fail=True)
    try:
        r = _run(stuck / "install.sh", home, https, "--lock-held")
        r2 = _run(again / "install.sh", home, https, "--lock-held")  # the leftover block meets the same part
    finally:
        for d in (d for d in program.rglob("*") if d.is_dir() and not d.is_symlink()):
            d.chmod(0o755)
    assert r.returncode == 1, r.stderr
    assert "the previous version couldn't be put back" in r.stderr, r.stderr
    assert f"curl -fsSL {https.url}/not-back/main/install.sh | sh" in r.stderr, r.stderr
    assert "still works" not in r.stderr, r.stderr
    assert r2.returncode == 1 and "the previous version couldn't be put back" in r2.stderr, r2.stderr
    assert (program / "tools/harmonify.previous/version").read_text(encoding="utf-8") == "old\n"  # kept, not nested
    assert _run(again / "install.sh", home, https, "--lock-held").returncode == 1
    assert _tree(program / "tools") | {"bin": _bin(program)} == before


@pytest.mark.symlinks
@pytest.mark.posix  # install.sh under sh; Windows installs with install.ps1
@pytest.mark.parametrize("stuck", [False, True])
def test_ctrl_c_during_install_puts_previous_back(https, tmp_path, stuck):
    """Ctrl+C (SIGINT to the whole process group, as a terminal sends it) while uv installs the new version: the
    script puts the previous tools/harmonify and bin/harmonify back byte for byte before it exits 130; when a part of
    the half-made one can't be deleted, it keeps the previous one as .previous and says it couldn't be put back."""
    import signal
    import time

    if stuck and os.geteuid() == 0:
        pytest.skip("root deletes a folder without write permission too")
    home = tmp_path / "home"
    program = _installed(home)
    before = _tree(program / "tools") | {"bin": _bin(program)}
    main = _release(https, tmp_path, f"ctrl-c-{stuck}", slow=True, stuck=stuck)
    env = {"HOME": str(home), "PATH": _sh_path(), "CURL_CA_BUNDLE": str(https.ca), "LANG": "C.UTF-8"}
    script = subprocess.Popen(["sh", "-s", "--", "--lock-held"], env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, start_new_session=True)
    script.stdin.write((main / "install.sh").read_text(encoding="utf-8"))
    script.stdin.close()
    try:
        deadline = time.monotonic() + 60
        while not (home / "uv-started").exists():
            assert script.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        assert (program / "tools/harmonify.previous").is_dir()  # swapped: the moment a stop must not spoil
        os.killpg(script.pid, signal.SIGINT)
        # longer than the stand-in uv's sleep 30: a SIGINT between its touch and its sleep is lost, and it sleeps on
        _, err = script.communicate(timeout=60)
        assert script.returncode == 130, err
    finally:
        if script.poll() is None:
            os.killpg(script.pid, signal.SIGKILL)
            script.wait()
        for d in (d for d in program.rglob("*") if d.is_dir() and not d.is_symlink()):
            d.chmod(0o755)
    if stuck:
        assert "the previous version couldn't be put back" in err, err
        assert (program / "tools/harmonify.previous/version").read_text(encoding="utf-8") == "old\n"
    else:
        assert _tree(program / "tools") | {"bin": _bin(program)} == before


@pytest.mark.symlinks
@pytest.mark.posix  # install.sh under sh; Windows installs with install.ps1
def test_changed_file_stops_install(https, tmp_path):
    """A wheel that differs from the manifest's hash: nothing in the program folder changes (a first install leaves
    none at all), and the script exits non-zero with the damaged-download text."""
    main = _release(https, tmp_path, "changed")
    wheel = main / "files/psutil-7.2.2-cp36-abi3-manylinux_2_17_x86_64.whl"
    wheel.write_bytes(b"psutil wheeL")  # same size, other bytes
    home = tmp_path / "fresh"
    r = _run(main / "install.sh", home, https, "--lock-held")
    assert r.returncode == 1 and en.TEXT["install.damaged"] in r.stderr
    assert not (home / ".local/share/harmonify").exists() and not (home / ".local/bin/harmonify").exists()
    program = _installed(home)
    before = _tree(program)
    assert _run(main / "install.sh", home, https, "--lock-held").returncode == 1
    assert _tree(program) == before


@pytest.mark.symlinks
@pytest.mark.posix  # install.sh under sh; Windows installs with install.ps1
def test_install_refuses_while_a_migration_runs(https, tmp_path):
    """With a migration holding the shared lock, the line run again stops with the busy text and changes
    nothing; harmonify update's call (--lock-held) goes on."""
    home = tmp_path / "home"
    program = _installed(home)
    before = _tree(program)
    main = _release(https, tmp_path, "busy")
    m = make("Cool_20261025-100000")
    holder = hold(m.folder, "shared")
    try:
        r = _run(main / "install.sh", home, https)
        assert r.returncode == 1 and en.TEXT["install.busy"] in r.stderr, r.stdout + r.stderr
        assert _tree(program) == before
        r = _run(main / "install.sh", home, https, "--lock-held")
        assert r.returncode == 0, r.stdout + r.stderr
        assert (program / "tools/harmonify/version").read_text(encoding="utf-8") == "new\n"
    finally:
        end(holder)
    shutil.rmtree(home)


@pytest.mark.symlinks
@pytest.mark.posix  # install.sh under sh; Windows installs with install.ps1
@pytest.mark.parametrize("how", ["absolute", "relative"])
def test_bundle_installs_from_its_own_folder(https, tmp_path, how):
    """`sh install.sh` in an unpacked release zip (a folder with spaces and parentheses, as a second download is
    named) installs from the script's own folder, never the current one, and records a bundle install. uv sees only
    the checked copies in the private temp folder: an unlisted file in files/ never reaches it. On macOS every file is
    marked as downloaded, as Safari or Finder leaves an unpacked zip, and nothing installed keeps the mark (Gatekeeper
    would refuse the uv)."""
    bundle = _bundle(tmp_path, "zip")
    (bundle / "files/evil-9.9-py3-none-any.whl").write_bytes(b"not listed")
    quarantine = ["/usr/bin/xattr", "-w", "com.apple.quarantine", "0081;6543a1b2;Safari;"]
    if sys.platform == "darwin":
        subprocess.run([*quarantine, *map(str, (p for p in bundle.rglob("*") if p.is_file()))], check=True)
    other = _bundle(tmp_path, "older")  # the current folder: picked up, it would be damaged
    (other / "files/psutil-7.2.2-cp36-abi3-manylinux_2_17_x86_64.whl").write_bytes(b"psutil wheeL")
    home = tmp_path / "home"
    if how == "absolute":
        r = _run(bundle / "install.sh", home, https, "--lock-held", piped=False, cwd=other)
    else:
        r = _run(Path("install.sh"), home, https, "--lock-held", piped=False, cwd=bundle)
    assert r.returncode == 0, r.stdout + r.stderr
    program = home / ".local/share/harmonify"
    assert (program / "tools/harmonify/version").read_text(encoding="utf-8") == "new\n"
    assert json.loads((program / "source.json").read_text(encoding="utf-8")) == {
        "files": release.PLACEHOLDER, "version": "0.3.0", "bundle": True}
    assert (program / "install.sh").read_bytes() == (bundle / "install.sh").read_bytes()
    links, mode, *listed = (home / "uv-find-links").read_text(encoding="utf-8").splitlines()
    assert not Path(links).is_relative_to(bundle) and mode == "700"
    assert sorted(listed) == ["harmonify-0.3.0-py3-none-any.whl", "psutil-7.2.2-cp36-abi3-manylinux_2_17_x86_64.whl"]
    if sys.platform == "darwin":
        marked = subprocess.run(["/usr/bin/find", str(program), "-xattrname", "com.apple.quarantine"],
                                capture_output=True, text=True, check=True).stdout
        assert (program / "uv/uv").is_file() and marked == "", marked


@pytest.mark.symlinks
@pytest.mark.posix  # install.sh under sh; Windows installs with install.ps1
def test_piped_run_ignores_a_bundle_in_the_current_folder(https, tmp_path):
    """`curl | sh` has no script folder: an old unpacked zip in the current folder is never read."""
    old = _bundle(tmp_path, "old")
    (old / "files/psutil-7.2.2-cp36-abi3-manylinux_2_17_x86_64.whl").write_bytes(b"psutil wheeL")
    main = _release(https, tmp_path, "piped")
    home = tmp_path / "home"
    r = _run(main / "install.sh", home, https, "--lock-held", cwd=old)
    assert r.returncode == 0, r.stdout + r.stderr
    source = json.loads((home / ".local/share/harmonify/source.json").read_text(encoding="utf-8"))
    assert source["bundle"] is False and source["files"] == f"{https.url}/piped/main"


@pytest.mark.symlinks
@pytest.mark.posix  # install.sh under sh; Windows installs with install.ps1
@pytest.mark.parametrize("what", ["changed", "missing", "uv-fails"])
def test_bundle_that_cant_install_says_to_get_the_zip_again(https, tmp_path, what):
    """A changed file, a file left out of a partial unpack, or a failing uv: nothing installed, and the repair line
    names the Releases page, never the placeholder host's curl line."""
    bundle = _bundle(tmp_path, what, fail=what == "uv-fails")
    wheel = bundle / "files/psutil-7.2.2-cp36-abi3-manylinux_2_17_x86_64.whl"
    if what == "changed":
        wheel.write_bytes(b"psutil wheeL")
    elif what == "missing":
        wheel.unlink()
    home = tmp_path / "home"
    r = _run(bundle / "install.sh", home, https, "--lock-held", piped=False)
    assert r.returncode == 1 and "curl -fsSL" not in r.stderr, r.stderr
    assert not (home / ".local/bin/harmonify").exists() and not (home / ".local/share/harmonify").exists()
    if what == "missing":
        assert "Installing harmonify failed:" in r.stderr and wheel.name in r.stderr
    else:
        assert en.TEXT["install.repair_bundle"] in r.stderr
        assert (en.TEXT["install.damaged"] if what == "changed" else "no solution for harmonify") in r.stderr


@pytest.mark.symlinks
@pytest.mark.posix  # install.sh under sh; Windows installs with install.ps1
@pytest.mark.parametrize("what", ["link", "python-dir"])
def test_bundle_refuses_a_link_or_a_python_folder_outside(https, tmp_path, what):
    """files/ takes regular files only (a link to the very same bytes too: it could point at a device), and the
    python entry's folder is a plain name, never `..`: either is a damaged bundle and nothing is installed."""
    bundle = _bundle(tmp_path, what)
    if what == "link":
        wheel = bundle / "files/psutil-7.2.2-cp36-abi3-manylinux_2_17_x86_64.whl"
        shutil.move(wheel, tmp_path / wheel.name)
        wheel.symlink_to(tmp_path / wheel.name)
    else:
        manifest = bundle / "manifest.json"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace('"dir": "20260602"', '"dir": ".."'),
                            encoding="utf-8")
    home = tmp_path / "home"
    r = _run(bundle / "install.sh", home, https, "--lock-held", piped=False)
    assert r.returncode == 1 and en.TEXT["install.damaged"] in r.stderr, r.stdout + r.stderr
    assert en.TEXT["install.repair_bundle"] in r.stderr and not (home / ".local/share/harmonify").exists()


@pytest.mark.symlinks
@pytest.mark.posix  # install.sh under sh; Windows installs with install.ps1
def test_installer_alone_says_to_unpack_the_zip(https, tmp_path):
    """The script without its manifest (copied alone, or a zip only partly unpacked) and still naming the placeholder
    host can never install: it says to unpack the whole zip and fetches nothing."""
    alone = tmp_path / "Downloads"
    alone.mkdir()
    shutil.copy(SH, alone / "install.sh")  # the repository's script: still the placeholder host
    home = tmp_path / "home"
    r = _run(alone / "install.sh", home, https, piped=False)
    assert r.returncode == 1 and en.TEXT["install.unpack"] in r.stderr, r.stderr
    assert "get.harmonify.example" not in r.stderr and not (home / ".local/share").exists()


@pytest.mark.symlinks
@pytest.mark.posix  # install.sh under sh; Windows installs with install.ps1
@pytest.mark.parametrize("host", [release.PLACEHOLDER, "https://nothing-answers.invalid/harmonify"])
def test_bundle_zip_unpacks_to_a_working_bundle(https, tmp_path, host):
    """An unpacked release has the platform's installer, the license and this checkout's guide, and still installs:
    from its own folder alone, also when the release names a host for the one-line installer."""
    import zipfile
    release.write(tmp_path / "out", "0.3.0", "3.13.13", _inputs(tmp_path, "zipped"), host)
    main = tmp_path / "out/main"
    z = release.bundle_zip(main, "0.3.0", update.PLATFORM, tmp_path / "zips")
    assert z.name == f"harmonify-0.3.0-{update.PLATFORM}.zip"
    guide = {"README.md", "LICENSE", "NOTICE", "docs/README.md", "docs/faq.md", "docs/guide.md", "docs/install.md", "docs/troubleshooting.md"}
    guide |= {f"docs/zh-CN/{name}.md" for name in ("README", "index", "faq", "guide", "install", "troubleshooting")}
    bundle = {p.relative_to(main).as_posix() for p in main.rglob("*") if p.is_file()}
    assert guide.isdisjoint(bundle)
    with zipfile.ZipFile(z) as archive:
        names = archive.namelist()
        assert sorted(names) == sorted(bundle | guide | {"THIRD_PARTY_NOTICES.md"})
        assert archive.read("THIRD_PARTY_NOTICES.md") == (REPO / "src/harmonify/THIRD_PARTY_NOTICES.md").read_bytes()
        assert b"THIRD_PARTY_NOTICES.md" in archive.read("NOTICE")  # the file NOTICE names is beside it
        assert "install.sh" in names and "install.ps1" not in names
        for name in guide:
            assert archive.read(name) == (REPO / name).read_bytes(), name
        archive.extractall(tmp_path / "unpacked")
    home = tmp_path / "home"
    r = _run(tmp_path / "unpacked/install.sh", home, https, "--lock-held", piped=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads((home / ".local/share/harmonify/source.json").read_text(encoding="utf-8"))["bundle"] is True


def _fake(path, out, code=0):
    path.write_text(f"#!/bin/sh\nprintf '%s\\n' \"{out}\"\nexit {code}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.mark.skipif(sys.platform != "darwin", reason="the installer's macOS checks")
@pytest.mark.parametrize("arm64, code, version, says", [
    ("1", 0, "26.0", "ok"), ("0", 0, "15.1", "intel"), ("sysctl: unknown oid 'hw.optional.arm64'", 1, "15.1", "intel"),
    (None, 0, "15.1", "cant_tell"), ("1", 0, "13.6.1", "old")])
def test_macos_needs_apple_silicon_and_macos_14(https, tmp_path, arm64, code, version, says):
    """Apple silicon read from the hardware (a Terminal under Rosetta says x86_64), never guessed: a sysctl that can't
    answer stops naming itself, never with the Intel text. macOS 14 or newer."""
    sysctl = _fake(tmp_path / "sysctl", arm64, code) if arm64 is not None else tmp_path / "no-sysctl"
    text = release.script("install.sh", https.url, https.url).replace("/usr/sbin/sysctl", str(sysctl))
    script = tmp_path / "install.sh"
    script.write_text(text.replace("/usr/bin/sw_vers", str(_fake(tmp_path / "sw_vers", version))), encoding="utf-8")
    r = _run(script, tmp_path / "home", https, "--lock-held")
    intel = en.TEXT["os.macos_intel"] in r.stderr
    if says == "ok":  # on to the download, which finds no release here
        assert en.TEXT["os.ok.macos"].format(version="26.0") + " ✓" in r.stdout and "manifest.json" in r.stderr, r.stderr
    elif says == "intel":
        assert intel and en.TEXT["os.macos_intel.fix"] in r.stderr, r.stderr
    elif says == "cant_tell":
        assert not intel and f"{sysctl} -n hw.optional.arm64" in r.stderr, r.stderr
    else:
        assert en.TEXT["os.old"].format(what="macOS", version="13.6.1", need="macOS 14") in r.stderr, r.stderr
    assert r.returncode == 1 and not (tmp_path / "home/.local/share/harmonify").exists()


@pytest.mark.posix  # install.sh under sh; Windows installs with install.ps1
@pytest.mark.parametrize("system", ["MINGW64_NT-10.0-22631", "MSYS_NT-10.0-22631", "UCRT64_NT-10.0-22631",
                                    "CYGWIN_NT-10.0-22631"])
@pytest.mark.parametrize("piped", [True, False])
def test_a_windows_bash_is_sent_to_powershell(https, tmp_path, system, piped):
    """Git Bash, MSYS2 or Cygwin on Windows: told to install in PowerShell (the zip's line, or the irm line for the
    one-line install), never that harmonify doesn't run there."""
    text = release.script("install.sh", https.url, https.url).replace("SYSTEM=$(uname -s)", f"SYSTEM={system}")
    script = tmp_path / "install.sh"
    script.write_text(text, encoding="utf-8")
    if not piped:
        (tmp_path / "manifest.json").write_text("{}", encoding="utf-8")  # an unpacked zip
    r = _run(script, tmp_path / "home", https, "--lock-held", piped=piped)
    line = f"irm {https.url}/install.ps1 | iex" if piped else en.TEXT["install.windows_bundle"]
    assert en.TEXT["install.windows_shell"].format(line=line) in r.stderr, r.stderr
    assert "doesn't run" not in r.stderr and r.returncode == 1


@pytest.mark.skipif(sys.platform != "darwin", reason="the login shells of macOS")
@pytest.mark.parametrize("has", [(), (".bash_profile",), (".bash_login",), (".bash_profile", ".bash_login")])
def test_macos_bash_path_line_goes_where_a_login_bash_reads_it(https, tmp_path, has):
    """A macOS Terminal starts a login bash, which reads the first of ~/.bash_profile, ~/.bash_login and ~/.profile
    (never ~/.bashrc): the line goes into the first of those there is, and none is made, as a new one would hide
    ~/.profile."""
    bundle = _bundle(tmp_path, "rc")
    home = tmp_path / "home"
    home.mkdir()
    for name in has:
        (home / name).write_text("export A=1", encoding="utf-8")
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "SHELL": "/bin/bash", "LANG": "C.UTF-8"}
    r = subprocess.run(["sh", str(bundle / "install.sh"), "--lock-held"], env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (home / ".profile").read_text(encoding="utf-8") == uninstall.RC_LINE + "\n"
    for name in (".bash_profile", ".bash_login"):
        want = None if name not in has else f"export A=1\n{uninstall.RC_LINE}\n" if name == has[0] else "export A=1"
        assert ((home / name).read_text(encoding="utf-8") if (home / name).exists() else None) == want, name
    assert not (home / ".bashrc").exists()


# --- the Windows script, for real ------------------------------------------------------------------------------------

STAND_IN_UV_CS = r"""
using System;
using System.IO;
using System.Threading;

// a stand-in uv.exe: `tool install` makes a fake harmonify with its commands (copies of itself), or half makes one and
// fails (STAND_IN_UV=fail), or says it started in a file and waits (slow:<file>), or does so until the file is deleted
// and then fails (hold:<file>); like uv, it refuses a command already in the bin folder that no installed tool owns.
// Anything else (harmonify.exe setup) does nothing
static class Program {
    static int Main(string[] args) {
        if (args.Length < 2 || args[0] != "tool" || args[1] != "install") return 0;
        string tools = Environment.GetEnvironmentVariable("UV_TOOL_DIR"), bin = Environment.GetEnvironmentVariable("UV_TOOL_BIN_DIR");
        string[] commands = { "harmonify.exe", "hmfy.exe", "harmonify-build.exe" };
        foreach (string c in commands) {
            if (File.Exists(Path.Combine(bin, c))) {
                Console.Error.WriteLine("error: Executable already exists: " + c + " (use --force to overwrite)");
                return 2;
            }
        }
        Directory.CreateDirectory(Path.Combine(tools, "harmonify"));
        Directory.CreateDirectory(bin);
        File.WriteAllText(Path.Combine(tools, "harmonify", "version"), "new\n");
        string mode = Environment.GetEnvironmentVariable("STAND_IN_UV") ?? "";
        if (mode == "fail") { Console.Error.WriteLine("error: no solution for harmonify"); return 1; }
        if (mode.StartsWith("slow:")) { File.WriteAllText(mode.Substring(5), ""); Thread.Sleep(60000); }
        if (mode.StartsWith("hold:")) {
            File.WriteAllText(mode.Substring(5), "");
            for (int i = 0; i < 600 && File.Exists(mode.Substring(5)); i++) Thread.Sleep(100);
            Console.Error.WriteLine("error: no solution for harmonify");
            return 1;
        }
        foreach (string c in commands) File.Copy(typeof(Program).Assembly.Location, Path.Combine(bin, c));
        return 0;
    }
}
"""

# the test server's certificate, trusted in the PowerShell running install.ps1 (Windows has no CURL_CA_BUNDLE)
TRUST_PS1 = """
Add-Type -TypeDefinition @'
using System.Security.Cryptography.X509Certificates;
public static class TestServer {
    public static string Thumbprint;
    public static bool Check(object sender, X509Certificate cert, X509Chain chain, System.Net.Security.SslPolicyErrors errors) {
        return new X509Certificate2(cert).Thumbprint == Thumbprint;
    }
}
'@
[TestServer]::Thumbprint = '{thumbprint}'
[Net.ServicePointManager]::ServerCertificateValidationCallback = [Delegate]::CreateDelegate(
    [Net.Security.RemoteCertificateValidationCallback], [TestServer].GetMethod('Check'))
"""


@pytest.fixture(scope="module")
def ps1_uv(tmp_path_factory):
    """install.ps1's stand-in uv.exe, built by Windows PowerShell's own C# compiler. install.ps1 refuses an elevated
    window, as it must: these tests run from a standard one, with Smart App Control not on."""
    from harmonify.system import win32

    if win32.elevated():
        pytest.skip("install.ps1 refuses an administrator window: run the suite from a standard one")
    with contextlib.suppress(OSError):
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\CI\Policy") as k:
            if winreg.QueryValueEx(k, "VerifiedAndReputablePolicyState")[0] == 1:
                pytest.skip("Smart App Control is on here: install.ps1 asks first, and it would block the stand-in uv")
    d = tmp_path_factory.mktemp("uv-standin")
    (d / "uv.cs").write_text(STAND_IN_UV_CS, encoding="utf-8")
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                    f"Add-Type -Path '{d / 'uv.cs'}' -OutputAssembly '{d / 'uv.exe'}' -OutputType ConsoleApplication"],
                   check=True, capture_output=True, timeout=120)
    return d / "uv.exe"


@pytest.fixture
def ps1(ps1_uv):
    """The stand-in uv.exe, for a test that runs install.ps1 for real: the account's Path and toast identity are put
    back afterwards, whatever the run did (a finished install changes both)."""
    with _user_settings_kept():
        yield ps1_uv


def _win_inputs(tmp_path, name, uv_exe):
    """A Windows release's inputs, with the stand-in uv."""
    import zipfile

    src = tmp_path / f"{name}-inputs"
    src.mkdir()
    with zipfile.ZipFile(src / "uv-x86_64-pc-windows-msvc.zip", "w") as z:
        z.write(uv_exe, "uv.exe")
    python = io.BytesIO()  # install.ps1 unpacks it itself (python\python.exe), so a real archive
    with tarfile.open(fileobj=python, mode="w:gz") as tar:
        info = tarfile.TarInfo("python/python.exe")
        info.size = 6
        tar.addfile(info, io.BytesIO(b"python"))
    (src / "cpython-3.13.13+20260602-x86_64-pc-windows-msvc-install_only_stripped.tar.gz").write_bytes(python.getvalue())
    (src / "harmonify-0.3.0-py3-none-any.whl").write_bytes(b"harmonify wheel")
    (src / "psutil-7.2.2-cp37-abi3-win_amd64.whl").write_bytes(b"psutil wheel")
    inputs = {"win_amd64": [("uv", src / "uv-x86_64-pc-windows-msvc.zip", ""),
                            ("python", next(src.glob("cpython-*")), "20260602"),
                            *(("wheel", w, "") for w in sorted(src.glob("*.whl")))]}
    return inputs


def _win_release(https, tmp_path, name, uv_exe):
    """A Windows release with the stand-in uv, served at <server>/<name>/main; its main/ folder."""
    release.write(https.root / name, "0.3.0", "3.13.13", _win_inputs(tmp_path, name, uv_exe), f"{https.url}/{name}/main")
    return https.root / name / "main"


def _win_bundle(tmp_path, name, uv_exe):
    """An unpacked Windows release zip with the stand-in uv, in a folder named like a second download, `<name> (1)`;
    its main/."""
    release.write(tmp_path / f"{name} (1)", "0.3.0", "3.13.13", _win_inputs(tmp_path, name, uv_exe), release.PLACEHOLDER)
    return tmp_path / f"{name} (1)" / "main"


WIN_COMMANDS = tuple(f"{c}.exe" for c in COMMANDS)


def _win_installed(local, *, python=False):
    """An installed harmonify 0.2.0 in %LOCALAPPDATA%\\Programs\\harmonify under `local`; with `python`, its
    tools\\harmonify\\Scripts\\python.exe runs this repository's harmonify (a venv over this one's packages)."""
    import sysconfig

    program = local / "Programs/harmonify"
    tool = program / "tools/harmonify"
    (tool / "Lib/site-packages/harmonify-0.2.0.dist-info").mkdir(parents=True)
    (program / "bin").mkdir()
    files.mark(program, "program")
    if python:
        subprocess.run([sys._base_executable, "-m", "venv", "--without-pip", str(tool)], check=True, timeout=120)
        (tool / "Lib/site-packages/this-repo.pth").write_text(
            f"import site; site.addsitedir({sysconfig.get_paths()['purelib']!r})\n", encoding="utf-8")
    (tool / "Lib/site-packages/harmonify-0.2.0.dist-info/METADATA").write_text("Name: harmonify\nVersion: 0.2.0\n",
                                                                              encoding="utf-8")
    (tool / "version").write_text("old\n", encoding="utf-8")
    for c in WIN_COMMANDS:
        (program / "bin" / c).write_bytes(b"old " + c.encode())
    return program


@contextlib.contextmanager
def _user_settings_kept():
    """The user's Path and harmonify's toast identity as they were before: a finished install changes both."""
    import winreg

    def read(key, name):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                return winreg.QueryValueEx(k, name)
        except FileNotFoundError:
            return None

    aumid = r"Software\Classes\AppUserModelId\Harmonify.Harmonify"
    path, name = read("Environment", "Path"), read(aumid, "DisplayName")
    try:
        yield
    finally:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
            if path is None:
                with contextlib.suppress(FileNotFoundError):
                    winreg.DeleteValue(k, "Path")
            else:
                winreg.SetValueEx(k, "Path", 0, path[1], path[0])
        if name is None:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, aumid)


def _ps_env(local, uv):
    env = {**os.environ, "LOCALAPPDATA": str(local), "STAND_IN_UV": uv}
    for var in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        env.pop(var, None)
    return env


# Ctrl+C back on for this PowerShell and what it starts, as in a window the user opened: a test run over SSH
# inherits it off (OpenSSH starts its sessions so), and nothing in the script's console would get the Ctrl+C
CTRL_C_PS1 = """
Add-Type -Namespace HmTest -Name Console -MemberDefinition '[DllImport("kernel32.dll")] public static extern bool SetConsoleCtrlHandler(System.IntPtr h, bool add);'
[void][HmTest.Console]::SetConsoleCtrlHandler([IntPtr]::Zero, $false)
"""


# install.ps1 reads the computer's own processor from the registry: on a computer that pretends (conftest), it reads x64
X64_PS1 = """
function Get-ItemProperty {
    if ($args[0] -like '*\\Session Manager\\Environment') { return [pscustomobject]@{ PROCESSOR_ARCHITECTURE = 'AMD64' } }
    Microsoft.PowerShell.Management\\Get-ItemProperty @args
}
""" if PRETEND_X64 else ""


def _ps_run(script, local, https, uv="", where=None, ctrl_c=False, **popen):
    """install.ps1 as the install line runs it (irm | iex), with %LOCALAPPDATA% at `local` and the stand-in uv's mode;
    the line runs from a script in `where` when given (beside `local` otherwise). `ctrl_c`: Ctrl+C on (CTRL_C_PS1)."""
    wrapper = (where or local.parent) / f"{local.name}-line.ps1"
    wrapper.write_text(X64_PS1 + (CTRL_C_PS1 if ctrl_c else "") + TRUST_PS1.replace("{thumbprint}", https.thumbprint) + f"\n$code = $null\n"
                       f"Invoke-Expression ([IO.File]::ReadAllText('{script}'))\nexit $code\n", encoding="utf-8")
    env = _ps_env(local, uv)
    argv = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(wrapper)]
    if popen:
        return subprocess.Popen(argv, env=env, **popen)
    return subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=180,
                          encoding="utf-8", errors="replace")


def _ps_file(script, local, cwd, uv=""):
    """install.ps1 as a customer runs it from an unpacked zip (-File), in `cwd`, with %LOCALAPPDATA% at `local`."""
    if X64_PS1:  # the script itself still runs by its own path, as with -File
        wrapper = local.parent / f"{local.name}-file.ps1"
        wrapper.write_text(f"{X64_PS1}\n& '{script}'\nexit $LASTEXITCODE\n", encoding="utf-8")
        script = wrapper
    argv = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    return subprocess.run(argv, env=_ps_env(local, uv), cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=180, encoding="utf-8", errors="replace")


def _end(script):
    """A script the test has to end, with its whole tree (the stand-in uv runs on in the script's console otherwise);
    the script alone if taskkill can't."""
    if script.poll() is not None:
        return
    with contextlib.suppress(subprocess.SubprocessError, OSError):
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(script.pid)], capture_output=True, timeout=60)
    try:
        script.wait(timeout=30)
    except subprocess.TimeoutExpired:
        script.kill()
        script.wait(timeout=30)


def _win_state(program):
    return _tree(program / "tools") | {"bin": _tree(program / "bin")}


@pytest.mark.windows
@pytest.mark.parametrize("how", ["fail", "held", "ok"])
def test_ps1_failed_install_restores_previous(ps1, https, tmp_path, how):
    """Windows: a failing uv install or a file held mid-swap leaves the previous version byte for byte."""
    local = tmp_path / "local"
    program = _win_installed(local)
    before = _win_state(program)
    main = _win_release(https, tmp_path, f"crux-{how}", ps1)
    if how == "ok":
        r = _ps_run(main / "install.ps1", local, https)
        assert r.returncode == 0, r.stdout + r.stderr
        assert (program / "tools/harmonify/version").read_text(encoding="utf-8") == "new\n"
        assert not [p for p in program.rglob("*.previous")]
        assert (program / "install.ps1").read_bytes() == (main / "install.ps1").read_bytes()
        assert files.marked(program) == "program"
        return
    with contextlib.ExitStack() as stack:
        if how == "held":  # open without delete sharing, as a virus scan may hold it: no rename
            stack.enter_context(open(program / "bin/hmfy.exe", "rb"))
        r = _ps_run(main / "install.ps1", local, https, uv="fail" if how == "fail" else "")
    assert r.returncode == 1, r.stdout + r.stderr
    assert _win_state(program) == before
    out = r.stdout + r.stderr
    assert en.TEXT["install.restored"].format(version="0.2.0") in out, out
    assert ("no solution for harmonify" if how == "fail" else "Installing harmonify failed:") in out, out
    if how == "fail":
        fresh = tmp_path / "fresh"
        assert _ps_run(main / "install.ps1", fresh, https, uv="fail").returncode == 1
        assert not (fresh / "Programs/harmonify").exists()


@pytest.mark.windows
def test_ps1_ctrl_c_during_install_puts_previous_back(ps1, https, tmp_path):
    """Ctrl+C in the install's window (every process in its console gets it) while uv installs the new version: the
    script puts the previous tools\\harmonify and bin commands back byte for byte before it ends."""
    import time

    local = tmp_path / "local"
    program = _win_installed(local)
    before = _win_state(program)
    main = _win_release(https, tmp_path, "ctrl-c", ps1)
    started = tmp_path / "uv-started"
    script = _ps_run(main / "install.ps1", local, https, uv=f"slow:{started}", ctrl_c=True, creationflags=subprocess.CREATE_NEW_CONSOLE,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 90
        while not started.exists():
            assert script.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        assert (program / "tools/harmonify.previous").is_dir()  # swapped: the moment a stop must not spoil
        ctrl_c = ("import ctypes, sys; k = ctypes.windll.kernel32; k.FreeConsole(); "
                  "sys.exit(0 if k.AttachConsole(int(sys.argv[1])) and k.SetConsoleCtrlHandler(None, 1) "
                  "and k.GenerateConsoleCtrlEvent(0, 0) else 1)")
        subprocess.run([sys.executable, "-c", ctrl_c, str(script.pid)], check=True, timeout=30)
        script.wait(timeout=60)  # its exit code says nothing: PowerShell ends a stopped -File script with 0
    finally:
        _end(script)
    assert _win_state(program) == before


@pytest.mark.windows
@pytest.mark.parametrize("leftover", ["tools", "bin"])
def test_ps1_leftover_previous_that_cant_go_stops_before_the_swap(ps1, https, tmp_path, leftover):
    """Windows: a held .previous leftover stops the script before the swap, the installed version kept and working."""
    local = tmp_path / "local"
    program = _win_installed(local, python=True)  # it starts: the leftover is the stale copy, not the one to keep
    if leftover == "tools":
        (program / "tools/harmonify.previous").mkdir()
        held = program / "tools/harmonify.previous/stale"
    else:
        held = program / "bin/harmonify.exe.previous"
    held.write_bytes(b"stale")
    before = _win_state(program)
    main = _win_release(https, tmp_path, f"leftover-{leftover}", ps1)
    with open(held, "rb"):  # no delete sharing
        r = _ps_run(main / "install.ps1", local, https, uv="fail")
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert _win_state(program) == before
    name = "harmonify.previous" if leftover == "tools" else "harmonify.exe.previous"
    assert f"{name}, left by an earlier install, can't be deleted" in out, out
    assert en.TEXT["install.restored"].format(version="0.2.0") in out, out


@pytest.mark.windows
def test_ps1_previous_that_cant_be_put_back_says_so(ps1, https, tmp_path):
    """A failed repair whose previous version Windows won't let be renamed back (a file in it held from the moment uv
    runs): the temp folder still goes, the text says the previous version couldn't be put back (never "still works")
    with the line, and the next run of the line puts it back."""
    local = tmp_path / "local"
    program = _win_installed(local, python=True)
    before = _win_state(program)
    main = _win_release(https, tmp_path, "not-back", ps1)
    started = tmp_path / "uv-started"
    script = _ps_run(main / "install.ps1", local, https, uv=f"hold:{started}", stdin=subprocess.DEVNULL,
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    try:
        import time

        deadline = time.monotonic() + 90
        while not started.exists():
            assert script.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        with open(program / "tools/harmonify.previous/version", "rb"):  # no delete sharing: no rename of the folder
            started.unlink()  # uv fails now
            out, _ = script.communicate(timeout=120)
    finally:
        _end(script)
    assert script.returncode == 1, out
    assert "the previous version couldn't be put back" in out and f"irm {https.url}/not-back/main/install.ps1 | iex" in out, out
    assert en.TEXT["install.restored"].format(version="0.2.0") not in out, out
    assert not list((tmp_path / "tmp").glob("harmonify-install-*"))
    r = _ps_run(main / "install.ps1", local, https, uv="fail")
    assert r.returncode == 1 and en.TEXT["install.restored"].format(version="0.2.0") in r.stdout, r.stdout + r.stderr
    assert _win_state(program) == before


@pytest.mark.windows
def test_ps1_changed_file_stops_install(ps1, https, tmp_path):
    """A wheel that differs from the manifest's hash: nothing in the program folder changes (a first install leaves
    none at all), and the script says the download is damaged."""
    main = _win_release(https, tmp_path, "changed", ps1)
    (main / "files/psutil-7.2.2-cp37-abi3-win_amd64.whl").write_bytes(b"psutil wheeL")  # same size, other bytes
    fresh = tmp_path / "fresh"
    r = _ps_run(main / "install.ps1", fresh, https)
    assert r.returncode == 1 and en.TEXT["install.damaged"] in r.stdout, r.stdout + r.stderr
    assert not (fresh / "Programs/harmonify").exists()
    local = tmp_path / "local"
    program = _win_installed(local)
    before = _tree(program)
    assert _ps_run(main / "install.ps1", local, https).returncode == 1
    assert _tree(program) == before


@pytest.mark.windows
def test_ps1_refuses_while_a_migration_runs(ps1, https, tmp_path):
    """Windows: with a migration holding the shared lock, the install line asks the installed harmonify's own
    Python, stops with the busy text and changes nothing."""
    local = tmp_path / "local"
    program = _win_installed(local, python=True)
    before = _tree(program)
    main = _win_release(https, tmp_path, "busy", ps1)
    m = make("Cool_20261025-100000")
    holder = hold(m.folder, "shared")
    try:
        r = _ps_run(main / "install.ps1", local, https)
    finally:
        end(holder)
    assert r.returncode == 1 and en.TEXT["install.busy"] in r.stdout, r.stdout + r.stderr
    assert _tree(program) == before


@pytest.mark.windows
@pytest.mark.parametrize("how", ["bundle", "alone", "uv-fails"])
def test_ps1_bundle_installs_from_its_own_folder(ps1, tmp_path, how):
    """The customer's -File run in an unpacked zip (a folder with spaces and parentheses, every file marked as from
    the internet, as Extract All leaves it) installs from the script's own folder, never the current one, records a
    bundle install and leaves no mark on what it installed. A failing uv says to get the zip again, never the
    placeholder host's line. The script copied alone says to unpack the whole zip and installs nothing."""
    import zipfile

    local = tmp_path / "local"
    if how == "alone":
        folder = tmp_path / "Downloads"
        folder.mkdir()
        shutil.copy(PS1, folder / "install.ps1")
        r = _ps_file(folder / "install.ps1", local, tmp_path)
        assert r.returncode == 1 and en.TEXT["install.unpack"] in r.stdout, r.stdout + r.stderr
        assert not (local / "Programs/harmonify").exists()
        return
    main = _win_bundle(tmp_path, how, ps1)
    z = release.bundle_zip(main, "0.3.0", "win_amd64", tmp_path / "zips")
    bundle = tmp_path / "harmonify (1)"
    with zipfile.ZipFile(z) as archive:
        archive.extractall(bundle)
    for f in (p for p in bundle.rglob("*") if p.is_file()):
        Path(f"{f}:Zone.Identifier").write_text("[ZoneTransfer]\nZoneId=3\n", encoding="ascii")  # as Extract All leaves it
    other = _win_bundle(tmp_path, "older", ps1)  # the current folder: picked up, it would be damaged
    (other / "files/psutil-7.2.2-cp37-abi3-win_amd64.whl").write_bytes(b"psutil wheeL")
    r = _ps_file(bundle / "install.ps1", local, other, uv="fail" if how == "uv-fails" else "")
    out = r.stdout + r.stderr
    program = local / "Programs/harmonify"
    if how == "uv-fails":
        assert r.returncode == 1 and en.TEXT["install.repair_bundle"] in out and "irm " not in out, out
        return
    assert r.returncode == 0, out
    assert json.loads((program / "source.json").read_text(encoding="utf-8"))["bundle"] is True
    assert (program / "install.ps1").read_bytes() == (bundle / "install.ps1").read_bytes()
    assert not Path(f"{program / 'uv/uv.exe'}:Zone.Identifier").exists()
    assert not Path(f"{program / 'install.ps1'}:Zone.Identifier").exists()


@pytest.mark.windows
@pytest.mark.parametrize("what", [pytest.param("link", marks=pytest.mark.symlinks), "python-dir"])
def test_ps1_bundle_refuses_a_link_or_a_python_folder_outside(ps1, tmp_path, what):
    """files\\ takes regular files only (a link to the very same bytes too: it could point at a device), and the
    python entry's folder is a plain name, never `..`: either is a damaged bundle and nothing is installed."""
    bundle = _win_bundle(tmp_path, what, ps1)
    wheel = bundle / "files/psutil-7.2.2-cp37-abi3-win_amd64.whl"
    if what == "link":
        shutil.move(wheel, tmp_path / wheel.name)
        wheel.symlink_to(tmp_path / wheel.name)
    else:
        manifest = bundle / "manifest.json"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace('"dir": "20260602"', '"dir": ".."'),
                            encoding="utf-8")
    local = tmp_path / "local"
    r = _ps_file(bundle / "install.ps1", local, tmp_path)
    out = r.stdout + r.stderr
    assert r.returncode == 1 and en.TEXT["install.damaged"] in out and en.TEXT["install.repair_bundle"] in out, out
    assert not (local / "Programs/harmonify").exists()


@pytest.mark.windows
def test_ps1_piped_run_ignores_a_bundle_beside_it(ps1, https, tmp_path):
    """irm | iex called from a script that sits in an old unpacked zip: the URL mode, and the old zip is never read."""
    old = _win_bundle(tmp_path, "old", ps1)
    (old / "files/psutil-7.2.2-cp37-abi3-win_amd64.whl").write_bytes(b"psutil wheeL")
    main = _win_release(https, tmp_path, "piped", ps1)
    local = tmp_path / "local"
    r = _ps_run(main / "install.ps1", local, https, where=old)  # irm | iex from a script in the old folder
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads((local / "Programs/harmonify/source.json").read_text(encoding="utf-8"))["bundle"] is False


def test_uv_names_the_pinned_python_for_every_platform():
    """release.py finds the pinned Python's archive for every platform it ships with the uv running here, whatever
    newer patches that uv knows and whatever machine builds the release."""
    keys = {e["key"] for e in release.python_downloads()}
    for platform, (_, suffix, _) in release.PLATFORMS.items():
        assert f"cpython-{release.PYTHON}-{suffix}" in keys, platform


def test_python_archive_must_match_the_builds_own_sums(tmp_path, monkeypatch):
    """The Windows installer unpacks Python's archive itself (uv never checks it there), so release.py refuses an
    archive that doesn't match python-build-standalone's SHA256SUMS, also one already in the cache."""
    import hashlib
    import json
    import subprocess

    listed = [{"key": "cpython-3.13.13-windows-x86_64-none", "url": "https://releases.example/github/"
               "python-build-standalone/releases/download/20260602/cpython-3.13.13%2B20260602-x86_64-pc-windows-msvc"
               "-install_only_stripped.tar.gz"}]
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, json.dumps(listed), ""))
    name = "cpython-3.13.13+20260602-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
    (tmp_path / name).write_bytes(b"tampered")
    good = hashlib.sha256(b"real").hexdigest()
    monkeypatch.setattr(release, "_text", lambda url: f"{good}  {name}\n")
    with pytest.raises(SystemExit, match="checksum"):
        release.python_archive("win_amd64", "3.13.13", tmp_path)
    (tmp_path / name).write_bytes(b"real")
    assert release.python_archive("win_amd64", "3.13.13", tmp_path) == (tmp_path / name, "20260602")
