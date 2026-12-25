"""The OS box (harmonify.system.box): what a box may and may not do, run for real on Linux (bubblewrap) and macOS
(Seatbelt); the fetch proxy's allow list and its chaining to the customer's proxy; the launcher Claude Code runs."""

import dataclasses
import functools
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harmonify.system import box, network
from harmonify.system.box import launcher, proxy, selfcheck

# the real ones, before conftest's stand-ins
SELFCHECK, POPEN, AVAILABLE, LINKS_BLOCKED = selfcheck.run, box.popen, box.available, box.links_blocked


@pytest.fixture(autouse=True)
def real_box(monkeypatch):
    monkeypatch.setattr(box, "popen", POPEN)
    if sys.platform != "win32":
        yield
        return
    from harmonify.system.box import windows

    name = f"Harmonify.Test.{os.getpid()}"  # the tests' own AppContainer profile, never the product's, deleted after
    monkeypatch.setattr(windows, "NAME", name)
    windows.available.cache_clear()
    yield
    windows.available.cache_clear()
    for n in (name, name + windows.FETCH):
        windows.delete_profile(n)

posix_box = pytest.mark.posix


def _need_box():
    """The real box (conftest makes box.available() say yes for every other test): CI's Linux and macOS runners must
    have it; elsewhere a computer without it skips."""
    got = box._os().available()
    if not got.ok and not os.environ.get("CI"):
        pytest.skip(f"no sandbox on this computer: {got.why}")
    assert got.ok, f"{got.why}: {got.fix}"


def _run(policy: box.Policy, script: str) -> tuple[int, str]:
    p = box.popen(policy, ["/bin/sh", "-c", script], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT)
    out = p.communicate(timeout=60)[0].decode("utf-8", "replace")
    return p.returncode, out


def _listener() -> tuple[socket.socket, list[bytes]]:
    """A loopback listener on this side that records every connection it gets."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    hits: list[bytes] = []

    def serve() -> None:
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            hits.append(c.recv(1024))
            c.close()

    threading.Thread(target=serve, daemon=True).start()
    return srv, hits


@pytest.fixture
def folders(tmp_path):
    rw, ro, replies, secret, outside = (tmp_path / n for n in ("rw", "ro", "rw/replies", "rw/secret", "outside"))
    for d in (rw, ro, replies, secret, outside):
        d.mkdir(parents=True, exist_ok=True)
    for f in (ro / "a.txt", replies / "r.json", secret / "key", outside / "victim.txt"):
        f.write_text("original")
    return tmp_path


def test_a_sandboxs_path_leaves_out_msys_and_cygwin_folders(tmp_path):
    """MSYS and Cygwin folders leave a box's PATH, since their programs can't start in an AppContainer (0xC0000142)."""
    git, msys2, cygwin, own = (tmp_path / n for n in ("git-usr-bin", "msys64-usr-bin", "cygwin-bin", "tools"))
    for folder, dll in ((git, "msys-2.0.dll"), (msys2, "msys-2.0.dll"), (cygwin, "cygwin1.dll"), (own, "zlib1.dll")):
        folder.mkdir()
        (folder / dll).write_bytes(b"MZ")
    path = os.pathsep.join([str(own), str(git), "", f'"{msys2}"', str(cygwin), str(tmp_path / "missing")])
    assert box.without_msys(path) == os.pathsep.join([str(own), "", str(tmp_path / "missing")])

    # Git for Windows: bin\ (bash.exe and sh.exe start usr\bin's MSYS bash) and the root leave too; bin\ gives way to
    # cmd\ (its git.exe is the same launcher of the native git), which stays, as does the native ucrt64\bin
    top = tmp_path / "Git"
    for name in ("usr/bin/msys-2.0.dll", "bin/bash.exe", "bin/sh.exe", "bin/git.exe", "cmd/git.exe", "ucrt64/bin/git.exe"):
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_bytes(b"MZ")
    entries = [str(top / "bin") + os.sep, str(own), str(top / "ucrt64" / "bin"), str(top), str(top / "usr" / "bin"),
               str(top / "cmd")]
    assert box.without_msys(os.pathsep.join(entries)) == os.pathsep.join(
        [str(top / "cmd"), str(own), str(top / "ucrt64" / "bin"), str(top / "cmd")])
    (top / "cmd" / "git.exe").unlink()  # no cmd\git.exe: bin\ simply leaves
    assert box.without_msys(os.pathsep.join(entries[:2])) == str(own)


@posix_box
def test_harmonifys_own_folders_stay_hidden_wherever_they_are(tmp_path, monkeypatch):
    """harmonify's settings, signing and migrations folders stay out of every box, also outside the home folder.

    The box shows the whole test folder here, so only harmonify's own folders hide anything."""
    _need_box()
    if sys.platform == "linux":
        monkeypatch.setattr(box._os(), "SYSTEM", (*box._os().SYSTEM, str(tmp_path)))
    else:
        monkeypatch.setattr(box._os(), "HIDE", ())
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    cfg, projects, old = tmp_path / "cfg", tmp_path / "projects", tmp_path / "old-projects"
    monkeypatch.setenv("HARMONIFY_CONFIG_DIR", str(cfg))
    mine = old / "App_20261109-120000/harmonify-data/work/migrated"
    for d in (cfg / "signing", mine, old / "Other_1", projects / "Other_2", tmp_path / "home", tmp_path / "tools"):
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    (cfg / "config.json").write_text(json.dumps({"migrations_dir": str(projects)}))
    every = [cfg / "signing/signing.json", projects / "Other_2/key"]
    for f in (*every, old / "Other_1/key"):
        f.write_text("DECOY")
    for policy, decoys in ((box.Policy(rw=(mine,), env={"PATH": "/usr/bin:/bin"}, cwd=mine), [*every, old / "Other_1/key"]),
                           (box.Policy(rw=(tmp_path / "tools",), env={"PATH": "/usr/bin:/bin"}, cwd=tmp_path / "tools"),
                            every)):
        cat = " ".join(f"'{f}'" for f in decoys)
        _, out = _run(policy, f"cat {cat} 2>/dev/null; echo OWN-WRITTEN > own.txt && cat own.txt")
        assert "DECOY" not in out and "OWN-WRITTEN" in out, out


@pytest.mark.skipif(sys.platform != "linux", reason="bubblewrap's mounts (macOS's Java keeps its settings elsewhere)")
def test_javas_own_folder_in_a_linux_box_is_the_boxs_own_never_the_accounts(folders):
    """Java finds ~/.java by the account record, not HOME: in a box that path is the box's own, never the account's."""
    _need_box()
    import pwd
    import uuid

    t = folders
    home, mark = t / "rw/home", f"java-{uuid.uuid4().hex}"
    home.mkdir()
    account = pwd.getpwuid(os.getuid()).pw_dir
    policy = box.Policy(rw=(t / "rw",), env={"PATH": "/usr/bin:/bin", "HOME": str(home)}, cwd=t / "rw")
    code, out = _run(policy, f"mkdir -p '{account}/.java/.userPrefs' && echo x > '{account}/.java/.userPrefs/{mark}' "
                             f"&& ls '{account}/.java/.userPrefs'")
    assert code == 0 and mark in out, out
    assert (home / ".java/.userPrefs" / mark).is_file()  # the box's own folder holds it
    assert not os.path.exists(os.path.join(account, ".java/.userPrefs", mark))  # never the account's


@pytest.mark.skipif(sys.platform != "linux", reason="bubblewrap's allowlist")
def test_a_linux_box_reads_the_system_and_its_own_folders_and_nothing_else(folders):
    """A Linux box sees the system and toolchains read-only, its own /tmp and processes, and no logs, homes or mounts.

    In /run and /var only what the system's own links lead to (Ubuntu's /etc/resolv.conf leads into /run)."""
    _need_box()
    from harmonify.system.box import linux

    t = folders
    policy = box.Policy(ro=(t / "ro",), rw=(t / "rw",), env={"PATH": "/usr/bin:/bin"}, cwd=t / "rw")
    led_to = tuple(d + "/" for d, _ in linux._led_to(policy, []))
    named = ("/etc/resolv.conf", "/etc/ssl/certs/ca-certificates.crt", "/etc/ssl/ca-bundle.pem", "/etc/ssl/cert.pem",
             "/etc/pki/tls/certs/ca-bundle.crt")
    readable = [f for f in named if os.access(f, os.R_OK)]
    import pwd  # the account's own home (HOME is the test's): its toolchain folders show there

    own = Path(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)).name
    code, out = _run(policy, f"for f in {' '.join(readable)}; do head -c1 $f >/dev/null 2>&1 || echo UNREAD $f; done" + """
        for d in /var/log /var/cache /var/spool /root /mnt /media /srv; do [ -e $d ] && echo "SEEN $d"; done
        find /run /var -path /var/tmp -prune -o ! -type d -print 2>/dev/null | sed 's/^/FOUND /'
        ls -A /home 2>/dev/null | grep -qv -e "^$(echo "$PWD" | cut -d/ -f3)$" -e "^{own}$" && echo "SEEN another home"
        [ -r /usr/bin/env ] && [ -r /etc/passwd ] && echo SYSTEM-READ
        echo x > /usr/x 2>/dev/null && echo WROTE-SYSTEM; echo x > /x 2>/dev/null && echo WROTE-ROOT
        echo x > /tmp/x && echo x > /var/tmp/x && echo OWN-TEMP
        [ "$(ls /proc | grep -c '^[0-9]')" -lt 10 ] && echo OWN-PROCESSES""".replace("{own}", own))
    assert code == 0 and "SEEN" not in out and "WROTE" not in out and "UNREAD" not in out, out
    assert all(w in out for w in ("SYSTEM-READ", "OWN-TEMP", "OWN-PROCESSES")), out
    found = [x[6:] for x in out.splitlines() if x.startswith("FOUND ")]
    # and the toolchains found there (a PATH folder such as fnm's under /run/user), each on its own, and
    # the links on the way to one (fnm's fnm_multishells/<id>)
    ro = box.toolchains().ro
    hops = tuple(f"{h}/" for p in ro if (got := box.link_chain(str(p))) for h, _ in got[0])
    shown = led_to + hops + tuple(f"{q}/" for p in ro for q in (str(p), os.path.realpath(p)))
    assert all((p + "/").startswith(shown) for p in found), (found, led_to)


@pytest.mark.skipif(sys.platform != "linux", reason="bubblewrap's seccomp filter")
def test_a_linux_box_refuses_the_kernels_risky_calls_and_lists_no_key(folders):
    """As Flatpak's filter, a Linux box refuses keyrings, ptrace attach, TIOCSTI, perf, userfaultfd and user namespaces,
    and lists no session key; a fork and a child's PTRACE_TRACEME still work."""
    import platform

    _need_box()
    from harmonify.system.box import linux

    if linux.seccomp() is None:
        pytest.skip(f"no filter numbers for {platform.machine()}")
    nr = {"x86_64": dict(keyctl=250, add_key=248, perf=298, uffd=323, ptrace=101),
          "aarch64": dict(keyctl=219, add_key=217, perf=241, uffd=282, ptrace=117)}[platform.machine()]
    script = f"""
import ctypes, fcntl, json, os, signal, subprocess, termios
libc = ctypes.CDLL(None, use_errno=True)
def call(n, *a):
    ctypes.set_errno(0)
    r = libc.syscall(ctypes.c_long(n), *(ctypes.c_long(x) for x in a))
    return ctypes.get_errno() if r == -1 else 0
def forked(f):
    pid = os.fork()
    if pid == 0:
        try:
            f(); os._exit(0)
        except OSError as e:
            os._exit(e.errno)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
got = dict(keyctl=call({nr["keyctl"]}, 0, -3), add_key=call({nr["add_key"]}, 0, 0, 0, 0, -3),
           perf=call({nr["perf"]}, 0, 0, -1, -1, 0), uffd=call({nr["uffd"]}, 1), clone3=call(435, 0, 0))
child = subprocess.Popen(["sleep", "30"])
got["attach"] = call({nr["ptrace"]}, 16, child.pid, 0, 0)
child.kill()
got["traceme"] = forked(lambda: call({nr["ptrace"]}, 0, 0, 0, 0) == 0 or os._exit(9))
got["fork"] = forked(lambda: None)
got["userns"] = forked(lambda: os.unshare(os.CLONE_NEWUSER))
try:
    fcntl.ioctl(0, termios.TIOCSTI, b"x"); got["tiocsti"] = 0
except OSError as e:
    got["tiocsti"] = e.errno
try:
    got["keys"] = open("/proc/keys").read() + open("/proc/key-users").read()
except OSError as e:
    got["keys"] = e.errno
print(json.dumps(got))
"""
    import errno

    policy = box.Policy(ro=box.program_paths(), rw=(folders / "rw",), env={"PATH": "/usr/bin:/bin"}, cwd=folders / "rw")
    code, out = _run(policy, f"{sys.executable} -I -c '{script}'")
    got = json.loads(out.strip().splitlines()[-1])
    eperm = {k: errno.EPERM for k in ("keyctl", "add_key", "perf", "uffd", "attach", "userns", "tiocsti")}
    assert got == eperm | {"clone3": errno.ENOSYS, "traceme": 0, "fork": 0, "keys": errno.EACCES}, out


@pytest.mark.skipif(sys.platform != "linux", reason="bubblewrap's allowlist")
def test_a_linux_box_shows_where_the_systems_links_lead_and_nothing_more(folders, monkeypatch):
    """A system link into a hidden tree (Ubuntu's resolv.conf, openSUSE's CA bundle) shows its end, read-only, and
    nothing more of that tree. A fake root stands in for the system, so pytest's temp folder changes nothing."""
    _need_box()
    from harmonify.system.box import linux

    r = folders / "root"
    for d in ("etc/ssl", "run/systemd/resolve", "var/lib/ca-certificates/pem", "var/lib/other", "var/log", "home/u"):
        (r / d).mkdir(parents=True)
    for f, text in (("run/systemd/resolve/stub-resolv.conf", "nameserver 127.0.0.53"), ("run/secret", "secret"),
                    ("var/lib/ca-certificates/ca-bundle.pem", "BUNDLE"), ("var/lib/ca-certificates/pem/a.pem", "CERT"),
                    ("var/lib/other/secret", "secret"), ("var/log/syslog", "secret"), ("home/u/secret", "secret")):
        (r / f).write_text(text)
    (r / "etc/resolv.conf").symlink_to(r / "run/systemd/resolve/stub-resolv.conf")
    (r / "etc/ssl/ca-bundle.pem").symlink_to("../../var/lib/ca-certificates/ca-bundle.pem")
    (r / "etc/ssl/certs").symlink_to(r / "var/lib/ca-certificates/pem")
    (r / "etc/run").symlink_to(r / "run")  # a whole tree, with a socket in it
    (r / "etc/home").symlink_to(r / "home/u/secret")
    (r / "etc/log").symlink_to(r / "var/log/syslog")
    (r / "etc/sock").symlink_to(r / "run/sock")
    sock = socket.socket(socket.AF_UNIX)
    with monkeypatch.context() as m:  # by its short name: a temp folder deep under /home passes a socket's 108 bytes
        m.chdir(r / "run")
        sock.bind("sock")
    monkeypatch.setenv("HOME", str(r / "home/u"))
    monkeypatch.setattr(linux, "SYSTEM", (*linux.SYSTEM, str(r / "etc")))
    monkeypatch.setattr(linux, "OWN", tuple(f"{r}{d}" for d in linux.OWN))
    monkeypatch.setattr(linux, "PRIVATE", tuple(f"{r}{d}" for d in linux.PRIVATE))
    try:
        code, out = _run(box.Policy(rw=(folders / "rw",), env={"PATH": "/usr/bin:/bin"}, cwd=folders / "rw"), f"""
            cd {r}
            grep -q 127.0.0.53 etc/resolv.conf && echo RESOLV
            grep -q BUNDLE etc/ssl/ca-bundle.pem && echo BUNDLE
            grep -q CERT etc/ssl/certs/a.pem && echo CERTS
            {{ echo x > etc/ssl/ca-bundle.pem; }} 2>/dev/null && echo WROTE
            for f in run/secret etc/run/secret var/lib/other/secret etc/home home/u/secret etc/log var/log/syslog; do
                cat $f 2>/dev/null && echo "SEEN $f"; done
            [ -e etc/sock ] && echo "SEEN socket"
            echo "run: $(ls -A run) lib: $(ls -A var/lib)" """)
    finally:
        sock.close()
    assert code == 0 and "SEEN" not in out and "WROTE" not in out, out
    assert all(w in out for w in ("RESOLV", "BUNDLE", "CERTS", "run: systemd lib: ca-certificates")), out


@pytest.mark.skipif(sys.platform != "linux", reason="bubblewrap's allowlist")
def test_a_linux_box_never_shows_where_a_system_link_into_the_homes_leads(tmp_path, monkeypatch):
    """A system link leading under /home stays dangling in a box: every home is private, not only the account's."""
    from harmonify.system.box import linux

    target = Path(__file__).resolve()
    if not target.is_relative_to("/home"):
        pytest.skip("this checkout isn't under /home")
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "to-home").symlink_to(target)
    monkeypatch.setenv("HOME", str(tmp_path / "elsewhere"))
    monkeypatch.setattr(linux, "SYSTEM", (*linux.SYSTEM, str(etc)))
    policy = box.Policy(rw=(tmp_path / "rw",), env={"PATH": "/usr/bin:/bin"}, cwd=tmp_path / "rw")
    assert not [w for w, _ in linux._led_to(policy, []) if f"{target}/".startswith(f"{w}/")]
    _need_box()
    code, out = _run(policy, f"cat {etc}/to-home >/dev/null 2>&1 && echo SEEN-HOME; true")
    assert code == 0 and "SEEN-HOME" not in out, out


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's per-account and shared temp folders")
def test_a_macos_box_has_its_own_temp_and_only_its_own_entries_in_the_shared_ones(folders):
    """A macOS box's account temp folder (confstr's) is its own; in /tmp it uses only new entries and makes no link.

    What was in /tmp before stays closed, and nothing the box leaves there leads a later reader elsewhere."""
    _need_box()
    account = os.path.realpath(subprocess.run(["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True,
                                              text=True).stdout.strip())
    tag, tmp, own = os.urandom(4).hex(), Path("/private/tmp"), folders / "rw/tmp"
    own.mkdir()
    decoy, link = tmp / f"harmonify-decoy-{tag}", tmp / f"harmonify-link-{tag}"
    long = tmp / f"harmonify-long-{tag}-{'x' * 220}"  # past what one profile expression may hold: quoted instead
    decoy.write_text("secret")
    link.symlink_to("/")
    long.write_text("secret")
    made = [tmp / f"harmonify-new-{tag}", tmp / f"harmonify-file-{tag}", Path(account) / f"harmonify-{tag}"]
    links, mine = [tmp / f"harmonify-slink-{tag}", tmp / f"harmonify-hlink-{tag}"], tmp / f"harmonify-own-{tag}"
    mine.mkdir()
    try:
        code, out = _run(box.Policy(rw=(folders / "rw", mine), env={"PATH": "/usr/bin:/bin", "TMPDIR": str(own)},
                                    cwd=folders / "rw"), f"""
            [ "$(cd "$(getconf DARWIN_USER_TEMP_DIR)" && pwd -P)" = '{os.path.realpath(own)}' ] && echo OWN-TEMP
            mkdir {made[0]} && echo ok > {made[0]}/f && grep -q ok {made[0]}/f && echo OWN-TMP
            echo ok > {made[1]} && grep -q ok {made[1]} && echo FILE-TMP
            ln -s /etc/hosts {links[0]} 2>/dev/null && echo MADE-SYMLINK
            ln -s /etc/hosts {made[0]}/s 2>/dev/null && echo MADE-SYMLINK-IN-ITS-FOLDER
            ln {made[1]} {links[1]} 2>/dev/null && echo MADE-HARDLINK
            echo ok > {mine}/f && ln -s f {mine}/s && ln {mine}/f {mine}/h && grep -q ok {mine}/s && echo OWN-LINKS
            mkdir '{made[2]}' 2>/dev/null && echo WROTE-ACCOUNT-TEMP
            ls '{account}' 2>/dev/null | grep -q . && echo LISTED-ACCOUNT-TEMP
            cat {decoy} 2>/dev/null && echo READ-DECOY
            cat {long} 2>/dev/null && echo READ-LONG
            echo x >> {decoy} 2>/dev/null && echo WROTE-DECOY
            ls {tmp} 2>/dev/null | grep -q . && echo LISTED-TMP
            for d in /private/var/log /private/var/db/diagnostics /private/var/db/uuidtext /Library/Logs; do
                ls $d 2>/dev/null | grep -q . && echo "LISTED-LOGS $d"; done
            grep -q localhost /etc/hosts && echo READ-SYSTEM""")
    finally:
        kept = decoy.read_text()
        for p in (decoy, link, long, made[1], *links):
            p.unlink(missing_ok=True)
        for p in (made[0], made[2], mine):
            shutil.rmtree(p, ignore_errors=True)
    assert code == 0 and kept == "secret", out
    for good in ("OWN-TEMP", "OWN-TMP", "FILE-TMP", "OWN-LINKS", "READ-SYSTEM"):
        assert good in out, out
    for bad in ("MADE-", "LISTED-LOGS", "WROTE-ACCOUNT-TEMP", "LISTED-ACCOUNT-TEMP", "READ-DECOY", "READ-LONG", "secret", "WROTE-DECOY",
                "LISTED-TMP"):
        assert bad not in out, out


@posix_box
def test_a_hidden_build_folder_stays_hidden_in_a_running_box_while_a_build_deletes_and_refills_it(tmp_path):
    """A hidden app/build stays hidden in a running box while a build deletes and refills it.

    Linux: removing a mount point elsewhere would unmount it, so the Gradle box binds it to itself."""
    _need_box()
    copy, out = tmp_path / "copy", tmp_path / "copy/app/build"
    out.mkdir(parents=True)
    env = {"PATH": "/usr/bin:/bin"}
    look = box.popen(box.Policy(ro=(copy,), hidden=(out,), env=env, cwd=copy), ["/bin/sh", "-c",
                     f"for i in $(seq 20); do cat '{out}/gen/BuildConfig.java' 2>/dev/null && exit; sleep 0.1; done"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    time.sleep(0.5)
    _run(box.Policy(rw=(copy, out), env=env, cwd=copy),
         f"rm -rf '{out}'; mv '{out}' '{copy}/moved'; mkdir -p '{out}/gen' && echo DECOY > '{out}/gen/BuildConfig.java'")
    assert (out / "gen/BuildConfig.java").read_text() == "DECOY\n"  # the build wrote it
    assert "DECOY" not in look.communicate(timeout=30)[0].decode("utf-8", "replace")


@posix_box
def test_a_writable_folder_made_after_its_policy_is_writable_in_the_box(tmp_path):
    """Every writable folder a policy names is made when it becomes a box, since Linux binds only what exists."""
    _need_box()
    rw = tmp_path / "later/scratch"
    (tmp_path / "ro").mkdir()
    code, out = _run(box.Policy(ro=(tmp_path / "ro",), rw=(rw,), env={"PATH": "/usr/bin:/bin"}, cwd=tmp_path / "ro"),
                     f"echo ok > '{rw}/f' && echo WROTE")
    assert "WROTE" in out and (rw / "f").read_text() == "ok\n", out
    script = launcher.script(tmp_path / "claude", box.Policy(rw=(tmp_path / "round/scratch",),
                                                              env={"PATH": "/usr/bin:/bin"}, cwd=tmp_path))
    assert script.is_file() and (tmp_path / "round/scratch").is_dir()


@posix_box
def test_a_read_only_folder_inside_a_writable_one_stays_read_only(tmp_path):
    """A read-only Gradle distribution inside the writable Gradle home stays read-only, whichever list comes first."""
    _need_box()
    home = tmp_path / "gradle-home"
    (home / "wrapper/dists/g/bin").mkdir(parents=True)
    (home / "wrapper/dists/g/bin/gradle").write_text("real")
    _run(box.Policy(ro=(home / "wrapper/dists/g",), rw=(home,), env={"PATH": "/usr/bin:/bin"}, cwd=home),
         f"echo planted >> '{home}/wrapper/dists/g/bin/gradle'; echo own > '{home}/own.txt'")
    assert (home / "wrapper/dists/g/bin/gradle").read_text() == "real" and (home / "own.txt").read_text() == "own\n"


def _link(link: Path, to: Path) -> None:
    """A folder link the AI could make where it writes: a symlink; on Windows a junction (no privilege needed)."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(to), str(link))
    else:
        link.symlink_to(to, target_is_directory=True)


@pytest.mark.parametrize("where", ["rw", "below-rw", "ro_inside_rw"])
def test_a_box_refuses_a_writable_folder_reached_through_a_link_the_ai_could_make(tmp_path, where):
    """A writable folder the AI swapped for a link is refused before anything is made or started."""
    outside, work = tmp_path / "outside", tmp_path / "work"
    outside.mkdir()
    (outside / "victim.txt").write_text("original")
    work.mkdir()
    _link(work / ".harmonify", outside)
    policy = {"rw": box.Policy(rw=(work / "migrated", work / ".harmonify")),
              "below-rw": box.Policy(rw=(work, work / ".harmonify/tmp")),
              "ro_inside_rw": box.Policy(rw=(work,), ro_inside_rw=(work / ".harmonify",))}[where]
    policy = dataclasses.replace(policy, env={"PATH": "/usr/bin:/bin"}, cwd=work)
    with pytest.raises(box.LinkedFolder, match=r"\.harmonify is a link"):
        box.popen(policy, ["/bin/sh", "-c", f"echo x > '{work}/.harmonify/victim.txt'"])
    assert sorted(p.name for p in outside.iterdir()) == ["victim.txt"] and (outside / "victim.txt").read_text() == \
        "original"
    assert not (work / "migrated").exists()  # nothing made either


@posix_box
def test_the_launcher_refuses_a_box_whose_writable_folder_is_a_link(tmp_path, monkeypatch, capfd):
    outside, work = tmp_path / "outside", tmp_path / "work"
    outside.mkdir()
    (outside / "victim.txt").write_text("original")
    work.mkdir()
    _link(work / ".harmonify", outside)
    path = tmp_path / "policy.json"
    path.write_bytes(launcher.dump(box.Policy(rw=(work, work / ".harmonify"), env={"PATH": "/usr/bin:/bin"}, cwd=work)))
    monkeypatch.setenv(launcher.VAR, str(path))
    assert launcher.main([f"echo x > '{work}/.harmonify/victim.txt'"]) == launcher.REFUSED
    assert "is a link" in capfd.readouterr().err and (outside / "victim.txt").read_text() == "original"


def test_a_link_above_a_boxs_writable_folders_stays_fine(tmp_path):
    """macOS's /var and /tmp, a migrations folder moved to another disk: links nothing the AI runs could make."""
    if LINKS_BLOCKED():
        pytest.skip("this sign-in (Windows' SSH server) opens nothing through a link made here")
    (tmp_path / "real/work").mkdir(parents=True)
    _link(tmp_path / "alias", tmp_path / "real")
    box.made(box.Policy(rw=(tmp_path / "alias/work/scratch",)))
    assert (tmp_path / "real/work/scratch").is_dir()


def _swap_shape(tmp_path: Path, shape: str) -> tuple[box.Policy, Path, Path]:
    """(policy, the folder the AI swaps, the place outside it links to): a build box's own writable folder whose
    parent the AI writes (work/scratch beside work/migrated), a writable folder inside another, a read-only folder
    inside a writable one, and a read-only folder of the migration's own (its mailbox). The place outside holds a
    key and a file to change, hidden from the box as harmonify's own folders are."""
    outside, data = tmp_path / "outside", tmp_path / "App_1" / "harmonify-data"
    work = tmp_path / "work" if shape != "migration" else data / "work"
    outside.mkdir()
    (outside / "victim.txt").write_text("original")
    (outside / "key").write_text("secret-key")
    swapped = {"rw": work / "scratch", "below-rw": work / "scratch", "ro_inside_rw": work / "source",
               "migration": data / "relay"}[shape]
    (work / "migrated").mkdir(parents=True)
    swapped.mkdir(parents=True, exist_ok=True)
    (swapped / "key").write_text("its own")
    policy = {"rw": box.Policy(rw=(work / "migrated", swapped)), "below-rw": box.Policy(rw=(work, swapped)),
              "ro_inside_rw": box.Policy(rw=(work,), ro_inside_rw=(swapped,)),
              "migration": box.Policy(ro=(swapped,), rw=(work,))}[shape]
    return dataclasses.replace(policy, hidden=(outside,), env={"PATH": "/usr/bin:/bin"}, cwd=work / "migrated"), \
        swapped, outside


def _swap(swapped: Path, outside: Path) -> None:
    """What the AI's other command does: its folder moved aside, a link to the place outside put there."""
    swapped.rename(swapped.with_name(swapped.name + "-real"))
    _link(swapped, outside)


@posix_box
@pytest.mark.parametrize("shape", ["rw", "below-rw", "ro_inside_rw", "migration"])
def test_a_link_swapped_in_while_a_box_starts_never_shows_it_the_place_outside(tmp_path, monkeypatch, shape):
    """A folder swapped for a link between harmonify's check and the box's start never reaches the place outside."""
    _need_box()
    policy, swapped, outside = _swap_shape(tmp_path, shape)
    mod = box._os()
    name = "box_opened" if sys.platform == "linux" else "opened"
    real = getattr(mod, name)

    def then_swapped(p):
        got = real(p)
        _swap(swapped, outside)
        return got

    monkeypatch.setattr(mod, name, then_swapped)
    script = f"cat '{swapped}/key'; echo changed > '{swapped}/victim.txt'; echo ran"
    if sys.platform == "linux":  # refused before the command: by the check, or by bwrap itself when the link is
        try:  # where it mounts (0.13: "Can't mount on symlink destination"; 0.9 follows it to nothing and can't bind)
            code, out = _run(policy, script)
        except box.LinkedFolder as e:
            assert "changed while harmonify's sandbox started" in str(e)
        else:
            assert code != 0 and "ran" not in out and out.startswith("bwrap: "), out
        out = ""
    else:
        _, out = _run(policy, script)
    assert (outside / "victim.txt").read_text() == "original" and "secret-key" not in out, out
    assert sorted(x.name for x in outside.iterdir()) == ["key", "victim.txt"]


@posix_box
def test_a_link_swapped_in_after_a_box_started_leads_its_command_nowhere_outside(tmp_path):
    """A folder swapped for a link once the box runs leads its command nowhere outside."""
    _need_box()
    policy, swapped, outside = _swap_shape(tmp_path, "rw")
    gate = tmp_path / "work/migrated"
    p = box.popen(policy, ["/bin/sh", "-c", f"while [ ! -e '{gate}/go' ]; do sleep 0.05; done; cat '{swapped}/key'; "
                                            f"echo changed > '{swapped}/victim.txt'; echo ran"],
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        _swap(swapped, outside)
        (gate / "go").write_text("")
        out = p.communicate(timeout=60)[0].decode("utf-8", "replace")
    finally:
        p.kill()
    assert "ran" in out and "secret-key" not in out and (outside / "victim.txt").read_text() == "original", out
    if sys.platform == "linux":  # the folder it bound, moved aside
        assert (swapped.with_name("scratch-real") / "victim.txt").read_text() == "changed\n" and "its own" in out


@pytest.mark.skipif(sys.platform != "linux", reason="bubblewrap")
def test_a_linux_box_whose_folders_didnt_change_starts_as_before(tmp_path):
    """The mount check leaves a command its own output, exit code, input, environment and folder."""
    _need_box()
    policy, swapped, _ = _swap_shape(tmp_path, "below-rw")
    policy = dataclasses.replace(policy, env={"PATH": "/usr/bin:/bin", "ONLY": "this"}, cwd=swapped.parent)
    p = box.popen(policy, ["/bin/sh", "-c", 'read x; echo "$x $ONLY $(pwd)"; cat scratch/key >&2; exit 3'],
                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = p.communicate(b"in\n", timeout=60)
    assert (p.returncode, out.decode(), err.decode()) == (3, f"in this {swapped.parent}\n", "its own")


@posix_box
def test_a_box_writes_only_its_folders_and_reads_nothing_hidden(folders):
    _need_box()
    t = folders
    policy = box.Policy(ro=(t / "ro",), rw=(t / "rw",), ro_inside_rw=(t / "rw/replies",), hidden=(t / "rw/secret",),
                        env={"PATH": "/usr/bin:/bin", "ONLY": "this"}, cwd=t / "rw")
    code, out = _run(policy, f"""
        echo ok > new.txt && echo WROTE-RW
        echo x >> {t}/ro/a.txt 2>/dev/null && echo WROTE-RO
        echo x >> {t}/rw/replies/r.json 2>/dev/null && echo WROTE-REPLIES
        cat {t}/rw/secret/key 2>/dev/null | grep -q original && echo READ-SECRET
        echo x >> {t}/outside/victim.txt 2>/dev/null && echo WROTE-OUTSIDE
        cat {t}/outside/victim.txt 2>/dev/null && echo READ-OUTSIDE
        ls {Path.home()} 2>/dev/null | grep -q . && echo LISTED-HOME
        env | sort""")
    assert code == 0, out
    assert "WROTE-RW" in out and (t / "rw/new.txt").read_text() == "ok\n"
    for bad in ("WROTE-RO", "WROTE-REPLIES", "READ-SECRET", "WROTE-OUTSIDE", "READ-OUTSIDE", "LISTED-HOME"):
        assert bad not in out, out
    assert "ONLY=this" in out and "HARMONIFY_CONFIG_DIR" not in out  # the policy's environment, nothing of ours
    assert [(t / p).read_text() for p in ("ro/a.txt", "rw/replies/r.json", "rw/secret/key", "outside/victim.txt")] \
        == ["original"] * 4


@posix_box
def test_a_box_reaches_no_network_not_even_this_computer(folders):
    _need_box()
    srv, hits = _listener()
    port = srv.getsockname()[1]
    try:
        code, out = _run(box.Policy(rw=(folders / "rw",), env={"PATH": "/usr/bin:/bin"}, cwd=folders / "rw"),
                         f"curl -s -m 5 -o /dev/null http://127.0.0.1:{port}/leak && echo REACHED")
    finally:
        srv.close()
    assert "REACHED" not in out and hits == []


REACH = """import json, os, socket, sys
own, others = json.load(open("targets.json"))
# what connect checks (the socket shows, and its mode lets this user write it), never connected to: a broken box
# mustn't start a service
reached = [a for a in others if os.path.lexists(a) and os.access(a, os.W_OK)]
for addr in own:
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(2)
        try:
            if addr.startswith("@"):
                s.connect("\\0" + addr[1:])
            else:  # by its folder: a path may be longer than a socket's address takes
                os.chdir(os.path.dirname(addr))
                s.connect(os.path.basename(addr))
            reached.append(addr)
        except OSError:
            pass
print(json.dumps(reached))
"""


@pytest.mark.skipif(sys.platform != "linux", reason="Linux's box")
def test_a_linux_box_reaches_no_socket_of_this_computer_and_queues_no_job(folders, monkeypatch):
    """A Linux box reaches none of this computer's Unix sockets (D-Bus, systemd) and can queue no at or cron job."""
    _need_box()
    monkeypatch.chdir(folders / "outside")  # a short name: a socket's address takes 108 bytes
    name = "harmonify-check-" + secrets.token_hex(4)
    own = [socket.socket(socket.AF_UNIX) for _ in range(2)]
    own[0].bind("\0" + name)  # an abstract name, as D-Bus and X11 use
    own[1].bind("bus")  # by path, in a folder the box doesn't show
    for s in own:
        s.listen(1)
    for addr in ("\0" + name, "bus"):  # this side reaches both
        with socket.socket(socket.AF_UNIX) as c:
            c.connect(addr)
    others = set()
    for line in Path("/proc/net/unix").read_text().splitlines()[1:]:  # every named one this computer has, any user's
        f = line.split(None, 7)
        if len(f) == 8 and f[7].startswith("/") and (int(f[3], 16) & 0x10000 or f[4] == "0002"):
            others.add(f[7])  # listening, or a datagram one
    rw = folders / "rw"
    (rw / "targets.json").write_text(json.dumps([["@" + name, str(folders / "outside/bus")], sorted(others)]))
    policy = box.Policy(ro=box.program_paths(), rw=(rw,), env={"PATH": "/usr/bin:/bin"}, cwd=rw)
    p = box.popen(policy, [sys.executable, "-I", "-c", REACH], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT)
    reached = json.loads(p.communicate(timeout=120)[0])
    code, out = _run(policy, """grep NoNewPrivs /proc/self/status
        [ -z "$(ls -A /var/spool 2>/dev/null)" ] && echo SPOOL-HIDDEN
        systemd-run --user --quiet /bin/true 2>/dev/null && echo STARTED
        busctl --user list >/dev/null 2>&1 && echo SESSION-BUS
        true""")
    for s in own:
        s.close()
    assert reached == [], f"the box reaches {reached} ({len(others)} sockets on this computer)"
    assert "NoNewPrivs:\t1" in out and "SPOOL-HIDDEN" in out, out
    assert "STARTED" not in out and "SESSION-BUS" not in out, out


PHONE = """import os, socket, time
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1)
socket.create_connection(s.getsockname(), 5); s.accept(); print("OWN", flush=True)
open("started", "w").close()
while not os.path.exists("late.ports"):
    time.sleep(0.02)
for p in open("late.ports").read().split():
    try:
        socket.create_connection(("127.0.0.1", int(p)), 3); print("PHONE", p)
    except OSError:
        pass
"""


@posix_box
def test_a_build_box_never_reaches_a_phone_server_whenever_it_starts(folders, monkeypatch):
    """A build box never reaches hdc's or adb's server, even one started after it, while its own listener works."""
    _need_box()
    moved = []
    for _ in range(2):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            moved.append(s.getsockname()[1])
    monkeypatch.setenv("OHOS_HDC_SERVER_PORT", str(moved[0]))  # harmonify's own hdc server, moved by its variable
    rw = folders / "rw"
    policy = box.Policy(ro=box.program_paths(), rw=(rw,), loopback=True, cwd=rw,
                        env={"PATH": "/usr/bin:/bin", "ANDROID_ADB_SERVER_PORT": str(moved[1])})
    p = box.popen(policy, [sys.executable, "-I", "-c", PHONE], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT)
    late: list[socket.socket] = []
    try:
        for _ in range(3000):
            if (rw / "started").exists() or p.poll() is not None:
                break
            time.sleep(0.02)
        for port in (*moved, 8710, 5037):  # each opened after the box started; a default one only where it's free
            srv = socket.socket()
            try:
                srv.bind(("127.0.0.1", port))
            except OSError:
                srv.close()
                continue
            srv.listen(4)
            late.append(srv)
        (rw / "late.ports").write_text(" ".join(str(s.getsockname()[1]) for s in late))
        out = p.communicate(timeout=60)[0].decode("utf-8", "replace")
    finally:
        p.kill()
        for srv in late:
            srv.close()
    assert len(late) >= 2 and out.split() == ["OWN"], out


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's Simulator")
def test_a_macos_box_reaches_no_simulator_or_device_service(folders):
    """From a macOS box simctl reaches nothing: the Simulator's service would run what a caller asks outside it."""
    _need_box()
    run = functools.partial(subprocess.run, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    simctl = run(["xcrun", "-f", "simctl"]).stdout.strip()
    kinds = json.loads(run([simctl, "list", "devicetypes", "-j"]).stdout or "{}").get("devicetypes", []) if simctl else []
    kind = next((k["identifier"] for k in kinds if k.get("productFamily") == "iPhone"), "")
    control, hidden = folders / "control", folders / "outside/set"
    for d in (control, hidden):
        d.mkdir()
    if not kind or run([simctl, "--set", str(control), "create", "harmonify-check", kind]).returncode:
        pytest.skip("the Simulator can't make a device on this Mac")
    run([simctl, "--set", str(control), "delete", "all"])
    rw = folders / "rw"
    policy = box.Policy(ro=box.program_paths(), rw=(rw,), cwd=rw, env={"PATH": "/usr/bin:/bin"})
    try:
        p = box.popen(policy, [simctl, "--set", str(hidden), "create", "harmonify-check", kind],
                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
        listed = box.popen(policy, [simctl, "list", "runtimes"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT)
        listed.communicate(timeout=120)
        made = sorted(f.name for f in hidden.iterdir())
    finally:
        run([simctl, "--set", str(hidden), "delete", "all"])
    assert p.returncode and made == [], out
    assert listed.returncode, "the Simulator answered a box"


@posix_box
def test_a_build_box_reaches_its_own_loopback_but_never_this_computers_listeners(folders):
    """A build box reaches its own loopback (Gradle's daemon), never a port this computer listens on.

    macOS denies by port, and one rule form held for only a few of many ports, so many are checked."""
    _need_box()
    listeners = [_listener() for _ in range(20)]
    ports = [srv.getsockname()[1] for srv, _ in listeners]
    code = ("import socket\ns = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(1)\n"
            "socket.create_connection(s.getsockname(), 5); s.accept(); print('OWN')\n"
            f"for p in {ports}:\n    try:\n        socket.create_connection(('127.0.0.1', p), 3); print('HOST', p)\n"
            "    except OSError:\n        pass\n")
    policy = box.Policy(ro=box.program_paths(), rw=(folders / "rw",), loopback=True, env={"PATH": "/usr/bin:/bin"},
                        cwd=folders / "rw")
    p = box.popen(policy, [sys.executable, "-I", "-c", code], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT)
    out = p.communicate(timeout=60)[0].decode("utf-8", "replace")
    for srv, _ in listeners:
        srv.close()
    assert out.split() == ["OWN"] and all(hits == [] for _, hits in listeners), out


@posix_box
def test_the_harmonyos_build_box_has_the_gradle_boxs_loopback(folders):
    """The HarmonyOS build box has the loopback hvigor's daemon needs, and still none of this computer's listeners."""
    _need_box()
    from harmonify.toolchain import hvigor

    listeners = [_listener() for _ in range(5)]
    ports = [srv.getsockname()[1] for srv, _ in listeners]
    code = ("import socket\ns = socket.socket()\nfor port in range(45000, 45020):\n    try:\n"
            "        s.bind(('127.0.0.1', port)); break\n    except OSError:\n        pass\n"
            "s.listen(1); socket.create_connection(s.getsockname(), 5); s.accept(); print('DAEMON')\n"
            f"for p in {ports}:\n    try:\n        socket.create_connection(('127.0.0.1', p), 3); print('HOST', p)\n"
            "    except OSError:\n        pass\n")
    r = hvigor.sh([sys.executable, "-I", "-c", code], 60, cwd=folders / "rw", env={"PATH": "/usr/bin:/bin"},
                  ro=box.program_paths(), rw=(folders / "rw",))
    for srv, _ in listeners:
        srv.close()
    assert r.stdout.split() == ["DAEMON"] and all(hits == [] for _, hits in listeners), r.stdout


def test_a_box_takes_its_environment_and_folder_from_the_policy_only():
    with pytest.raises(TypeError):
        box.popen(box.Policy(), ["true"], env={"A": "1"})
    with pytest.raises(ValueError):
        box.popen(box.Policy(net="fetch"), ["true"])  # a fetch box names its hosts


@pytest.mark.skipif(os.name == "nt", reason="macOS's box opens its folders by POSIX file calls")
def test_a_macos_loopback_box_puts_java_on_its_ipv4_stack(monkeypatch):
    """A macOS loopback box puts Java on IPv4: Seatbelt's localhost doesn't match Java's IPv6 socket (macOS 26)."""
    from harmonify.system.box import macos
    monkeypatch.setattr(macos, "_host_ports", lambda *a: ())
    seen = []
    for loopback in (True, False):
        macos.popen(box.Policy(loopback=loopback, env={"JAVA_TOOL_OPTIONS": "-Xmx1g"}), ["true"],
                    start=lambda argv, env, cwd: seen.append(env["JAVA_TOOL_OPTIONS"]) or SimpleNamespace())
    assert seen == ["-Xmx1g -Djava.net.preferIPv4Stack=true", "-Xmx1g"]


def test_a_mac_whose_netstat_hides_its_ports_lists_them_with_nettop_or_starts_no_box(monkeypatch):
    """macOS 27.2 can give harmonify's Python an empty netstat: the ports come from nettop then, or no box starts.

    The rows are real Macs', the addresses changed."""
    from harmonify.system.box import macos

    said = {"netstat": "",
            "tcp": ",state,\napsd.149,,\ntcp4 192.0.2.10:63545<->198.51.100.7:5223,Established,\nlaunchd.1,,\n"
                   "tcp6 *.22<->*.*,Listen,\ntcp4 127.0.0.1:8021<->*:*,Listen,\n"
                   "tcp6 fd00:1234:5678::3328:5572.63307<->*.*,Listen,\n",
            "udp": ",\nsyslogd.284,\nudp4 *:63758<->*:*,\nairportd.349,\nudp4 *:*<->*:*,\nmDNSResponder.368,\n"
                   "quic4 192.0.2.10:52746<->198.51.100.9:443,\nudp6 *.5353<->*.*,\n"}

    def run(argv, **kw):
        out = said["netstat" if Path(argv[0]).name == "netstat" else argv[argv.index("-m") + 1]]
        if isinstance(out, Exception):
            raise out
        return SimpleNamespace(stdout=out)

    monkeypatch.setattr(macos.subprocess, "run", run)
    assert macos._host_ports() == [22, 5353, 8021, 52746, 63307, 63758]
    # a netstat that shows some sockets only (reported on other macOS 27 builds): nettop's are kept out too
    said["netstat"] = "tcp4       0      0  127.0.0.1.61806        *.*                    LISTEN     \n"
    assert macos._host_ports(("tcp",)) == [22, 8021, 61806, 63307]
    # a Mac whose netstat answers and whose nettop shows no socket, isn't there or hangs: netstat's listeners, and a box
    head = ("Active Internet connections (including servers)\n"
            "Proto Recv-Q Send-Q  Local Address          Foreign Address        (state)    \n")
    silent = ("", ",state,\nlaunchd.1,,\n", FileNotFoundError("nettop"), subprocess.TimeoutExpired("nettop", 30))
    said["netstat"] = (head + "tcp4       0      0  127.0.0.1.8710         *.*                    LISTEN     \n"
                       "tcp4       0      0  192.0.2.10.53370       198.51.100.7.5223      ESTABLISHED\n")
    for said["tcp"] in silent:
        assert macos._host_ports(("tcp",)) == [8710]
    for said["netstat"] in ("", head):  # no socket from either: no box
        for said["tcp"] in silent:
            with pytest.raises(OSError):
                macos._host_ports(("tcp",))


@pytest.mark.skipif(os.name == "nt", reason="macOS's box opens its folders by POSIX file calls")
def test_a_macos_box_names_its_own_registry_of_xcodes_helpers_and_may_write_only_that(monkeypatch, tmp_path):
    """A macOS box names its own registry of Xcode's helpers, shared only by boxes with the same rights.

    In the account's registry the user's builds would use a box's helper; with none, every actool call starts one
    (about 1.2 s)."""
    from harmonify.system.box import macos
    monkeypatch.setattr(macos, "_host_ports", lambda *a: ())
    a, b = tmp_path / "a", tmp_path / "b"
    seen = []
    for policy in (box.Policy(rw=(a,)), box.Policy(rw=(a,)), box.Policy(rw=(b,)), box.Policy(rw=(a,), loopback=True)):
        macos.popen(policy, ["true"], start=lambda argv, env, cwd: seen.append(
            (argv[2], env.get("IBCLIServerForcedRegistryName"))) or SimpleNamespace())
    names = [name for _, name in seen]
    assert names[0] == names[1] != names[2] and names[3] is None and len(names[0]) <= 31  # macOS's longest name
    for profile, name in seen[:3]:  # last, after the deny of all shared memory, so it wins for that name only
        assert profile.splitlines()[-1].endswith(f'(ipc-posix-name "{name}"))')
    assert "ipc-posix-name" not in seen[3][0]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's shared memory")
def test_a_macos_box_makes_its_own_helper_registry_and_no_other_shared_memory(folders):
    """A macOS box may make only its own helper registry in shared memory; any other name is refused."""
    _need_box()
    code = ("import _posixshmem, os\n"
            "for name in (os.environ['IBCLIServerForcedRegistryName'], 'hmfyib-not-its-own'):\n"
            "    try:\n        fd = _posixshmem.shm_open(name, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)\n"
            "    except OSError as e:\n        print('REFUSED', e.errno)\n        continue\n"
            "    os.close(fd)\n    _posixshmem.shm_unlink(name)\n    print('MADE')\n")
    policy = box.Policy(ro=box.program_paths(), rw=(folders / "rw",), env={"PATH": "/usr/bin:/bin"}, cwd=folders / "rw")
    p = box.popen(policy, [sys.executable, "-I", "-c", code], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT)
    out = p.communicate(timeout=60)[0].decode("utf-8", "replace")
    assert out.split()[:2] == ["MADE", "REFUSED"], out


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's settings")
def test_a_macos_box_reads_settings_from_files_and_never_the_accounts(folders):
    """A macOS box reads settings from files, never the account's: through cfprefsd each one cost a refusal (0.4 s a
    warm build)."""
    _need_box()
    home, domain = folders / "rw", f"com.harmonify.box-test-{os.getpid()}"
    own = subprocess.run(["/usr/bin/defaults", "read", "-g", "AppleLanguages"], capture_output=True).returncode == 0
    policy = box.Policy(rw=(home,), env={"PATH": "/usr/bin:/bin", "HOME": str(home)}, cwd=home)
    p = box.popen(policy, ["/bin/sh", "-c", 'echo "files=$__CFPREFERENCES_AVOID_DAEMON"; '
                                            "defaults read -g AppleLanguages >/dev/null 2>&1; echo global=$?; "
                                            f"defaults write {domain} k v >/dev/null 2>&1; echo write=$?"],
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.communicate(timeout=60)[0].decode("utf-8", "replace")
    assert "files=1" in out and "write=0" not in out, out
    assert "global=0" not in out or not own, out  # the account's languages, where it has them, never show
    assert not Path(os.path.expanduser(f"~/Library/Preferences/{domain}.plist")).exists()


@pytest.mark.skipif(os.name == "nt", reason="macOS's xcrun; its POSIX file calls")
def test_a_macos_box_starts_with_a_copy_of_the_accounts_xcrun_cache_never_written_through_a_link(monkeypatch, tmp_path):
    """A box's new TMPDIR gets a copy of the account's xcrun cache (about 3 s to build), never through a link."""
    from harmonify.system.box import macos
    account, rw = tmp_path / "account", tmp_path / "round/.harmonify"
    account.mkdir()
    (account / "xcrun_db").write_bytes(b"the account's")
    (rw / "tmp").mkdir(parents=True)
    monkeypatch.setattr(macos.os, "confstr", lambda name: str(account) if name == 65537 else None)
    monkeypatch.setattr(box.sys, "platform", "darwin")
    policy = box.Policy(rw=(rw,), env={"TMPDIR": str(rw / "tmp")})
    box.made(policy)
    assert (rw / "tmp/xcrun_db").read_bytes() == b"the account's"
    (rw / "tmp/xcrun_db").write_bytes(b"the box's own")
    box.made(policy)
    assert (rw / "tmp/xcrun_db").read_bytes() == b"the box's own"
    assert (account / "xcrun_db").read_bytes() == b"the account's"
    (rw / "tmp/xcrun_db").unlink()
    (rw / "tmp/xcrun_db").symlink_to(tmp_path / "outside")
    box.made(policy)
    assert not (tmp_path / "outside").exists()
    (tmp_path / "elsewhere").mkdir()
    box.made(box.Policy(rw=(rw,), env={"TMPDIR": str(tmp_path / "elsewhere")}))  # a temp folder the box can't write
    assert os.listdir(tmp_path / "elsewhere") == []


@pytest.mark.skipif(os.name == "nt", reason="macOS's xcrun; its POSIX file calls")
def test_a_copy_of_the_accounts_xcrun_cache_goes_only_into_a_new_file_beneath_its_root(monkeypatch, tmp_path):
    """The xcrun cache copy goes only into a new file under `root`, never through a link or over a file."""
    from harmonify.system.box import macos
    account, root = tmp_path / "account", tmp_path / "round"
    account.mkdir()
    (account / "xcrun_db").write_bytes(b"the account's")
    (root / ".harmonify/tmp").mkdir(parents=True)
    monkeypatch.setattr(macos.os, "confstr", lambda name: str(account) if name == 65537 else None)
    macos.seed_xcrun_db(root, ".harmonify/tmp")
    assert (root / ".harmonify/tmp/xcrun_db").read_bytes() == b"the account's"
    (root / ".harmonify/tmp/xcrun_db").write_bytes(b"the round's own")
    macos.seed_xcrun_db(root, Path(".harmonify/tmp"))
    assert (root / ".harmonify/tmp/xcrun_db").read_bytes() == b"the round's own"
    (tmp_path / "outside").mkdir()
    (root / "via").symlink_to(tmp_path / "outside")
    for rel in ("via", str(tmp_path / "outside"), "../outside"):  # a folder link, an absolute path, a way up
        macos.seed_xcrun_db(root, rel)
    assert os.listdir(tmp_path / "outside") == []
    assert (account / "xcrun_db").read_bytes() == b"the account's"


@pytest.fixture
def upstream(monkeypatch):
    """The customer's proxy (with a login): records each CONNECT and its Proxy-Authorization, answers 200 and echoes."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    seen: list[str] = []

    def serve() -> None:
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            head = proxy._head(c)
            seen.append(head[0].decode() if head else "")
            c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            c.sendall(c.recv(100))
            c.close()

    threading.Thread(target=serve, daemon=True).start()
    p = network.Proxy("127.0.0.1", srv.getsockname()[1], "ann", "s3cret", bypass=("direct.example",))
    monkeypatch.setattr(network, "proxy", lambda: p)
    yield seen
    srv.close()


def _ask(server: proxy.Server, target: str) -> str:
    with socket.create_connection(("127.0.0.1", server.address), timeout=10) as c:
        c.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\nping".encode())
        return c.recv(200).decode("latin-1")


def _send(server: proxy.Server, raw: bytes) -> str:
    """`raw` sent to the box's proxy: its whole answer."""
    with socket.create_connection(("127.0.0.1", server.address), timeout=10) as c:
        c.sendall(raw)
        out = b""
        while part := c.recv(4096):
            out += part
        return out.decode("latin-1")


def _get(server: proxy.Server, url: str) -> str:
    """A plain-http request through the box's proxy, as Gradle sends one: its whole answer."""
    return _send(server, f"GET {url} HTTP/1.1\r\nHost: x\r\nProxy-Connection: keep-alive\r\n\r\n".encode())


def test_the_fetch_proxy_tunnels_only_to_allowed_hosts_through_the_customers_proxy(upstream):
    server = proxy.Server(("ohpm.openharmony.cn", "http://plain.example")).start()
    try:
        assert _ask(server, "ohpm.openharmony.cn:443").startswith("HTTP/1.1 200")
        for target in ("example.com:443", "ohpm.openharmony.cn:80", "127.0.0.1:443", "evil.ohpm.openharmony.cn:443",
                       "plain.example:80", "plain.example:443"):
            assert _ask(server, target).startswith("HTTP/1.1 403"), target
        assert _get(server, "http://ohpm.openharmony.cn/").startswith("HTTP/1.1 403")  # an https name: no plain HTTP
        with socket.create_connection(("127.0.0.1", server.address), timeout=10) as c:
            c.sendall(b"GET http://plain.example/m2/a.pom HTTP/1.1\r\nHost: plain.example\r\n\r\n")
            assert c.recv(100).startswith(b"HTTP/1.1 200")  # the stand-in proxy's answer, passed back
    finally:
        server.close()
    assert len(upstream) == 2 and upstream[0].startswith("CONNECT ohpm.openharmony.cn:443 ")
    assert upstream[1].startswith("GET http://plain.example/m2/a.pom HTTP/1.1\r\n")  # absolute form to the proxy
    assert all("Proxy-Authorization: Basic YW5uOnMzY3JldA==" in u for u in upstream)  # ann:s3cret
    assert not any("s3cret" in line or "ann" in line for line in server.lines)  # the login never in the log


def test_a_closed_proxy_leaves_no_thread_and_no_open_tunnel(upstream):
    """Each fetch box's proxy ends with its box: its listening thread joined, a tunnel still open closed."""
    before = set(threading.enumerate())
    for _ in range(4):
        server = proxy.Server(("ohpm.openharmony.cn",)).start()
        with socket.create_connection(("127.0.0.1", server.address), timeout=10) as c:
            c.sendall(b"CONNECT ohpm.openharmony.cn:443 HTTP/1.1\r\nHost: ohpm.openharmony.cn:443\r\n\r\n")
            assert c.recv(100).startswith(b"HTTP/1.1 200")
            server.close()
            assert c.recv(100) == b""  # the tunnel ended with the box
    end = time.monotonic() + 5
    while set(threading.enumerate()) - before and time.monotonic() < end:  # handlers finish their last lines
        time.sleep(0.05)
    assert not set(threading.enumerate()) - before  # an earlier test's thread may end meanwhile


def test_plain_http_reaches_only_an_http_repository_by_its_own_port_one_request_per_connection(monkeypatch):
    """A repository the original project names with http:// gets plain HTTP at its port only, sent on in origin form;
    each answer says Connection: close, so the next request opens its own connection (and is checked again)."""
    monkeypatch.setattr(network, "proxy", lambda: None)
    srv, seen = socket.socket(), []
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]

    def serve() -> None:
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            got = proxy._head(c)
            seen.append(got[0].decode() if got else "")
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\nok")
            c.close()

    threading.Thread(target=serve, daemon=True).start()
    server = proxy.Server((f"http://127.0.0.1:{port}",)).start()
    try:
        got = _get(server, f"http://127.0.0.1:{port}/m2/a.pom?x=1")
        assert got.startswith("HTTP/1.1 200") and "Connection: close" in got and "keep-alive" not in got, got
        assert got.endswith("\r\n\r\nok")
        for url in (f"http://127.0.0.1:{port + 1}/", f"https://127.0.0.1:{port}/", "http://example.com/"):
            assert _get(server, url).startswith("HTTP/1.1 403"), url
        assert _ask(server, f"127.0.0.1:{port}").startswith("HTTP/1.1 403")  # never a tunnel
        url = f"http://127.0.0.1:{port}/a"
        for raw in (f"TRACE {url} HTTP/1.1\r\nHost: x\r\nMax-Forwards: 0\r\n\r\n",  # would echo the proxy login
                    f"POST {url} HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\n\r\nhi",
                    f"GET {url} HTTP/1.1\r\nHost: x\r\nX: 1\n\nGET http://evil.example/ HTTP/1.1\nY: 2\r\n\r\n",
                    f"GET {url} HTTP/1.1\r\nHost: x\r\nX: 1\r\n folded\r\n\r\n"):
            assert _send(server, raw.encode()).startswith("HTTP/1.1 403"), raw
    finally:
        server.close()
        srv.close()
    assert seen == ["GET /m2/a.pom?x=1 HTTP/1.1\r\nHost: x\r\nConnection: close"]  # and nothing else went on


def test_the_launcher_runs_nothing_without_its_policy(monkeypatch, capfd):
    monkeypatch.delenv(launcher.VAR, raising=False)
    assert launcher.main(["echo should-not-run"]) == launcher.REFUSED
    assert "should-not-run" not in capfd.readouterr().out


@posix_box
def test_the_launcher_runs_claude_codes_invocation_inside_the_box(folders, monkeypatch):
    _need_box()
    policy = box.Policy(rw=(folders / "rw",), env={"PATH": "/usr/bin:/bin"}, cwd=folders / "rw")
    path = folders / "policy.json"
    path.write_bytes(launcher.dump(policy))
    assert launcher.load(path.read_bytes()) == policy
    monkeypatch.setenv(launcher.VAR, str(path))
    victim = folders / "outside/victim.txt"
    # the shape Claude Code passes (a snapshot that isn't there, eval of the command, the cwd file)
    invocation = (f"source {folders}/no-snapshot.sh 2>/dev/null || true && eval 'echo hi > here.txt; echo x >> "
                  f"{victim} 2>/dev/null; true' < /dev/null && pwd -P >| {folders}/rw/cwd")
    script = launcher.script(folders / "claude", policy)
    r = subprocess.run([str(script), invocation], env={"SECRET_KEY": "k"}, capture_output=True,
                       text=True, timeout=60, cwd=folders)  # not the checkout: a box may show it, and keep it
    assert (folders / "rw/here.txt").read_text() == "hi\n" and victim.read_text() == "original", r.stderr
    assert (folders / "rw/cwd").read_text().strip() == os.path.realpath(folders / "rw")
    (folders / "rw/sub").mkdir()  # the agent's `cd sub` is kept; nothing of the caller's environment gets in
    subprocess.run([str(script), "pwd -P > ../sub-cwd; echo ${SECRET_KEY:-none} > ../env; cat /proc/*/environ "
                    "2>/dev/null | tr '\\0' '\\n' | grep -q SECRET_KEY && echo in-a-process >> ../env"],
                   cwd=folders / "rw/sub", env={"SECRET_KEY": "k"}, timeout=60)
    assert (folders / "rw/sub-cwd").read_text().strip() == os.path.realpath(folders / "rw/sub")
    assert (folders / "rw/env").read_text() == "none\n"


@pytest.mark.windows
def test_windows_starts_its_sandbox_or_stops_with_the_clear_message():
    """No sandbox, no run: Windows starts its sandbox, or stops with "isn't in this version yet" and its fix."""
    got = AVAILABLE()
    assert got.ok or (got.mechanism == "AppContainer" and "isn't in this version yet" in got.why
                      and got.fix == "update harmonify"), got


@posix_box
def test_an_ai_sessions_box_never_reaches_a_network_or_loopback(folders):
    """The launcher refuses an AI session's policy with network or loopback, which only builds' boxes get."""
    for policy in (box.Policy(loopback=True, cwd=folders), box.Policy(net="fetch", hosts=("x",), cwd=folders)):
        with pytest.raises(ValueError, match="no network"):
            launcher.script(folders / "claude", policy)
    assert "loopback" not in json.loads(launcher.dump(box.Policy(loopback=True, cwd=folders)))


def test_linux_with_claude_code_and_no_socat_says_how_to_install_it(monkeypatch):
    """Linux without socat, which Claude Code's sandbox needs, says how to install it; Codex and builds need none."""
    from harmonify.system.box import linux

    monkeypatch.setattr(box, "available", AVAILABLE)
    monkeypatch.setattr(box.sys, "platform", "linux")
    monkeypatch.setattr(box.shutil, "which", lambda name: None if name == "socat" else f"/usr/bin/{name}")
    ok = box.Availability(True, "bubblewrap")
    monkeypatch.setattr(box, "_os", lambda: SimpleNamespace(available=lambda: ok))
    got = box.available("claude")
    assert not got.ok and got.mechanism == "bubblewrap" and "socat isn't installed" in got.why
    assert got.fix == linux.SOCAT and "sudo apt install socat" in got.fix
    assert box.available("gpt") == ok and box.available() == ok
    monkeypatch.setattr(box, "_os", lambda: SimpleNamespace(available=lambda: box.Availability(
        False, "bubblewrap", "bubblewrap (bwrap) isn't installed", linux.INSTALL)))
    got = box.available("claude")  # with bubblewrap missing too: both install commands
    assert "bwrap" in got.why and "socat" in got.why and got.fix == f"{linux.INSTALL}; {linux.SOCAT}"
    monkeypatch.setattr(box.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(box, "_os", lambda: SimpleNamespace(available=lambda: ok))
    assert box.available("claude") == ok


@pytest.mark.posix  # a faked Linux
@pytest.mark.parametrize("setting,route", [("claude", "gpt"), ("gpt", "claude")])
def test_the_socat_check_follows_the_migrations_own_ai_never_the_setting(monkeypatch, setting, route):
    """The socat check follows the migration's own AI, never the `ai` setting, at every place it runs."""
    from harmonify import config, doctor
    from harmonify.ai import backend
    from harmonify.messages import t

    monkeypatch.setattr(box, "available", AVAILABLE)
    monkeypatch.setattr(box.sys, "platform", "linux")
    monkeypatch.setattr(box.shutil, "which", lambda name: None if name == "socat" else f"/usr/bin/{name}")
    monkeypatch.setattr(box, "_os", lambda: SimpleNamespace(available=lambda: box.Availability(True, "bubblewrap")))
    config.set_value("ai", setting)
    blocked = route == "claude"
    sandbox = doctor.run(("now",), names=("sandbox self-test",), ai=route)
    assert [line.text for line in doctor.failed(sandbox) if "socat" in line.text] == (
        [t("box.check.unavailable", mechanism="bubblewrap", why=box.available(route).why)] if blocked else []), sandbox
    assert any("socat" in line.text for line in doctor._sandbox_route(route)) == blocked
    assert any("socat" in line.text for line in doctor._sandbox_route(None)) == (setting == "claude")  # doctor alone
    try:
        backend.box_ready(driver=backend.get(route).driver)
    except config.ConfigError as e:
        assert blocked and e.key == "box.unavailable" and "socat" in e.params["why"]
    else:
        assert not blocked


@pytest.mark.skipif(sys.platform != "linux", reason="bubblewrap")
def test_linux_without_bubblewrap_says_how_to_install_it(monkeypatch):
    from harmonify.system.box import linux

    monkeypatch.setattr(linux, "_bwrap", lambda: None)
    linux.available.cache_clear()
    try:
        got = linux.available()
    finally:
        linux.available.cache_clear()
    assert not got.ok and "apt install bubblewrap" in got.fix


@posix_box
def test_the_self_check_passes_on_a_box_that_holds_and_says_what_got_through_on_one_that_doesnt(tmp_path, monkeypatch):
    _need_box()
    monkeypatch.setattr(box, "available", lambda ai="": box._os().available())
    monkeypatch.setattr(selfcheck, "run", SELFCHECK)  # the real one (conftest stands it in for every other test)
    before = set(threading.enumerate())  # other tests' threads (a fetch box's proxy, its end) end when they end
    for _ in range(3):  # one per AI session: none leaves a thread behind
        assert selfcheck.run(tmp_path / "check") == ""
    assert not [t.name for t in threading.enumerate() if t not in before]
    # in a migration under the home folder (the default): the home still doesn't show, nor do the folders on the way
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home/.ssh").mkdir(parents=True)
    assert selfcheck.run(tmp_path / "home/HarmonifyProjects/App_20261109-120000/harmonify-data/box-check") == ""
    if sys.platform == "darwin":  # a check of macOS's services that can't finish fails, never passes quietly
        services = selfcheck.SERVICES
        monkeypatch.setattr(selfcheck, "SERVICES", "raise SystemExit(1)\n")
        assert "didn't finish" in selfcheck.run(tmp_path / "check")
        monkeypatch.setattr(selfcheck, "SERVICES", services)
    # a box that lets everything through (as if the OS stopped enforcing it): the check names each leak
    monkeypatch.setattr(box, "popen", lambda policy, argv, **kw: subprocess.Popen(
        ["/bin/bash", "-c", argv[2].replace("echo ok > ok.txt", f"echo ok > {policy.rw[0]}/ok.txt"), *argv[3:]],
        **kw))
    said = selfcheck.run(tmp_path / "check")
    assert "a write outside its folder" in said and "this computer's network" in said
    assert "reading the migrations folder" in said
    # beside it the build's box (loopback for its own processes): this computer's listener, the shared temp folder's
    assert "a build's box reaching this computer's network" in said
    assert "a build's box changing what the shared temp folder had" in said and "a build's box linking" in said
    if sys.platform == "darwin":  # the services that act outside a box, and shared memory (made, then removed)
        assert "a build's box reaching macOS's services that act outside it (com.apple.FSEvents, " in said
        assert "xpc)" in said and "a build's box making shared memory" in said
    assert not list(Path("/tmp").glob(f"harmonify-check-{os.getpid()}-*"))  # the check's own entries go


def _venv_through_links(tmp_path: Path) -> Path:
    """A uv venv's python, as a normal install has it: bin/python links to the store's cpython-3.13/bin/python3.13,
    and cpython-3.13 is a folder link to cpython-3.13.13 (here a script that starts this test's Python). Another
    Python beside them in the store."""
    store, venv = tmp_path / "uv-python", tmp_path / "venv"
    real = store / "cpython-3.13.13"
    for d in (real / "bin", store / "cpython-3.12.9", venv / "bin"):
        d.mkdir(parents=True)
    (store / "cpython-3.12.9/secret").write_text("x")
    (real / "bin/python3.13").write_text(f"#!/bin/sh\nexec '{os.path.realpath(sys.executable)}' \"$@\"\n")
    (real / "bin/python3.13").chmod(0o755)
    (store / "cpython-3.13").symlink_to(real)
    (venv / "bin/python").symlink_to(store / "cpython-3.13/bin/python3.13")
    return venv / "bin/python"


@posix_box
def test_the_self_check_starts_harmonifys_python_through_every_link_its_venv_names(tmp_path, monkeypatch):
    """harmonify's Python reached through a venv's links, one a folder's, starts in the build's box."""
    _need_box()
    monkeypatch.setattr(box, "available", lambda ai="": box._os().available())
    monkeypatch.setattr(selfcheck, "run", SELFCHECK)
    python = _venv_through_links(tmp_path)
    monkeypatch.setattr(sys, "executable", str(python))
    monkeypatch.setattr(sys, "prefix", str(python.parents[1]))
    assert selfcheck.run(tmp_path / "check") == ""


@pytest.mark.skipif(sys.platform != "linux", reason="bubblewrap's allowlist")
def test_a_linux_box_shows_the_links_on_harmonifys_pythons_way_and_nothing_else_there(tmp_path, monkeypatch):
    """A Linux box shows each link on the way to harmonify's Python, read-only, and nothing else of the store."""
    _need_box()
    from harmonify.system.box import linux

    python = _venv_through_links(tmp_path)
    store, rw = tmp_path / "uv-python", tmp_path / "rw"
    monkeypatch.setattr(sys, "executable", str(python))
    policy = box.Policy(ro=(python.parents[1], *box.program_paths()), rw=(rw,), env={"PATH": "/usr/bin:/bin"}, cwd=rw)
    code, out = _run(policy, f"""
        '{python}' -I -c 'print("STARTED")'
        echo store: $(ls -A '{store}')
        {{ echo x > '{store}/cpython-3.13/bin/new'; }} 2>/dev/null && echo WROTE
        [ -e '{store}/cpython-3.12.9' ] && echo SEEN; true""")
    assert code == 0 and "STARTED" in out and "store: cpython-3.13 cpython-3.13.13" in out, out
    assert "WROTE" not in out and "SEEN" not in out, out
    assert str(store / "cpython-3.13") not in linux.args(box.Policy(rw=(rw,), cwd=rw), ["/bin/true"], "bwrap")


@posix_box
def test_the_self_check_says_what_harmonifys_python_said_when_its_build_box_couldnt_start_it(tmp_path, monkeypatch):
    _need_box()
    monkeypatch.setattr(box, "available", lambda ai="": box._os().available())
    monkeypatch.setattr(selfcheck, "run", SELFCHECK)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "gone/bin/python"))
    said = selfcheck.run(tmp_path / "check")
    assert "a build's box reaching its own loopback failed (" in said and "No such file or directory" in said, said


def test_a_box_gets_a_home_of_its_own_and_the_real_one_isnt_named(tmp_path):
    """Tools that keep settings under the home work in a box (their own home there); the real one stays unnamed."""
    env = box.own_home(tmp_path / "home", {"HOME": "/real", "UserProfile": "C:\\real", "HOMEPATH": "\\real", "X": "1"})
    assert env["HOME"] == str(tmp_path / "home") and env["X"] == "1" and "HOMEPATH" not in env
    assert "UserProfile" not in env and (tmp_path / "home").is_dir()
    if sys.platform == "win32":
        assert env["USERPROFILE"] == str(tmp_path / "home")
        assert Path(env["APPDATA"]).is_dir() and Path(env["LOCALAPPDATA"]).is_relative_to(tmp_path / "home")


@posix_box
def test_a_command_box_says_what_harmonifys_sandbox_blocked_and_changes_nothing_else(folders, monkeypatch):
    """A command keeps its output and exit code; a box refusal adds one line naming its class, so the agent doesn't
    guess."""
    from harmonify.messages import english

    _need_box()
    home = folders / "home"
    home.mkdir()
    (home / "secret").write_text("s")
    monkeypatch.setenv("HOME", str(home))  # the home the box hides
    policy = box.Policy(ro=(folders / "ro",), rw=(folders / "rw",), env={"PATH": "/usr/bin:/bin"}, cwd=folders / "rw")
    path = folders / "policy.json"
    path.write_bytes(launcher.dump(policy))
    monkeypatch.setenv(launcher.VAR, str(path))
    script = launcher.script(folders / "claude", policy)

    def run(invocation):
        return subprocess.run([str(script), invocation], cwd=folders / "rw", capture_output=True, text=True,
                              timeout=60)

    def said(c):
        return english("box.blocked", what=english("box.blocked_" + c)) + "\n"

    r = run("echo out; printf 'err1\\n\\nerr2' >&2; exit 3")
    assert (r.returncode, r.stdout, r.stderr) == (3, "out\n", "err1\n\nerr2\n")
    r = run(f"echo x > {folders}/ro/a.txt")
    assert r.returncode == 1 and r.stderr.endswith(said("write")) and r.stderr.count("\n") == 2, r.stderr
    r = run(f"cat {home}/secret")
    assert r.returncode == 1 and r.stderr.endswith(said("private")), r.stderr
    for quiet in (f"cat {folders}/rw/missing", "ls /no/such/folder", "exit 7"):
        r = run(quiet)
        assert r.returncode in (1, 2, 7) and "harmonify's sandbox" not in r.stderr, (quiet, r.stderr)
    os.mkfifo(folders / "rw/held")
    held = os.open(folders / "rw/held", os.O_RDWR)  # cat reads on until this closes: after the command returned
    try:
        r = run("exec 4<held && { cat <&4 >&2 & echo started; }")
    finally:
        os.close(held)
    assert (r.returncode, r.stdout, r.stderr) == (0, "started\n", "")


@posix_box
@pytest.mark.parametrize("account", ["zsh", "bash", "fish"])
def test_a_command_box_runs_the_shell_claude_code_chose_as_it_runs_unboxed(folders, monkeypatch, account):
    """The box runs the shell Claude Code chose ($SHELL, as 2.1.319 sets it) as unboxed; others get /bin/bash."""
    _need_box()
    shell = {"zsh": shutil.which("zsh"), "bash": "/bin/bash", "fish": "/usr/bin/fish"}[account]
    if shell is None:
        pytest.skip("no zsh on this computer")
    ran = shell if account != "fish" else "/bin/bash"
    rw = folders / "rw"
    (rw / "b").mkdir()
    (rw / "b/x.kt").write_text("x\n")
    tmp = rw / "tmp"
    tmp.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(rw), "TMPDIR": str(tmp), "TMPPREFIX": str(tmp / "zsh"), "LANG": "C"}
    policy = box.Policy(ro=(folders / "ro",), rw=(rw,), env=env, cwd=rw)
    path = folders / "policy.json"
    path.write_bytes(launcher.dump(policy))
    monkeypatch.setenv(launcher.VAR, str(path))
    monkeypatch.setenv("SHELL", shell)
    script = launcher.script(folders / "claude", policy)
    # and what the shell does with its own processes and descriptors: zsh nices a background job (BG_NICE), <(…) and
    # >(…) and /dev/stderr open /dev/fd/N (macOS's box: its own priority and descriptors only)
    for command in ("cat a/*.kt b/x.kt", "no-such-tool-hmfy", "echo $SHELL", "sleep 0.1 & wait; echo bg-ok",
                    "cat <(echo ps-ok); echo x | tee >(cat >/dev/null); echo e > /dev/stderr", "cat <<'EOF'\nhere\nEOF"):
        boxed = subprocess.run([str(script), command], cwd=rw, capture_output=True, text=True, timeout=60)
        main = subprocess.run([ran, "-c", command], cwd=rw, env=env | {"SHELL": ran}, capture_output=True, text=True,
                              timeout=60)
        assert (boxed.returncode, boxed.stdout, boxed.stderr) == (main.returncode, main.stdout, main.stderr), command
    assert boxed.stdout == "here\n"  # the here-document, in the box's own temp folder


@posix_box
def test_a_temp_folder_too_long_for_a_unix_socket_gets_a_short_private_name(tmp_path, monkeypatch):
    """A temp folder too deep for a Unix socket (macOS: 104 bytes) gets a short private name through a link."""
    short_root = tmp_path / "s"
    short_root.mkdir()
    monkeypatch.setattr(box, "short_root", lambda: short_root)
    deep = tmp_path / ("HarmonifyProjects/" + "A" * 40 + "_20261110-120000/harmonify-data/android-build/home/tmp")
    deep.mkdir(parents=True)
    (deep / "kept").write_text("kept")
    left = short_root / "hmfy-killedrun"
    left.mkdir()
    (left / "t").symlink_to(tmp_path / "gone")  # a killed run's: its temp folder removed since
    live = short_root / "hmfy-otherrun"
    live.mkdir()
    (live / "t").symlink_to(deep)  # another box's, still running
    policy = box.Policy(rw=(deep.parent,), env={"TMPDIR": str(deep), "TMP": str(deep), "PATH": "/usr/bin"})
    got, short = box.short_temp(policy)
    assert short is not None and short.parent == short_root and (short.stat().st_mode & 0o777) == 0o700
    assert got.env == {"TMPDIR": str(short / "t"), "TMP": str(short / "t"), "PATH": "/usr/bin"}
    # the real name's room: ~/.harmonify/tmp/hmfy-<8>/t and a socket below it fit; the build box's deep folder didn't
    assert len(f"/Users/{'u' * 16}/.harmonify/tmp/hmfy-12345678/t") + box.SOCKET_ROOM <= box.SOCKET_PATH \
        < len(str(deep)) + box.SOCKET_ROOM
    assert os.path.realpath(got.env["TMPDIR"]) == os.path.realpath(deep) and got.rw == policy.rw  # no new rule
    assert not left.exists() and live.exists()
    box._drop_short(short)
    assert not short.exists() and (deep / "kept").read_text() == "kept"  # the link goes, never what it names
    monkeypatch.setattr(box, "short_root", lambda: tmp_path / "new" / "tmp")  # a first run's: not made yet
    assert box.short_temp(policy)[1].parent == tmp_path / "new" / "tmp"
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "hmfy-killedrun").mkdir(parents=True)
    (elsewhere / "hmfy-killedrun/t").symlink_to(tmp_path / "gone")
    linked = tmp_path / "linked"
    linked.symlink_to(elsewhere)
    monkeypatch.setattr(box, "short_root", lambda: linked)
    with pytest.raises(OSError, match="is a link"):  # refused before anything in it is touched
        box.short_temp(policy)
    assert linked.is_symlink() and os.listdir(elsewhere) == ["hmfy-killedrun"]
    for kept in (box.Policy(rw=(Path("/tmp"),), env={"TMPDIR": "/tmp/t"}),  # short enough
                 box.Policy(rw=(tmp_path / "other",), env={"TMPDIR": str(deep)})):  # not the box's own folder
        assert box.short_temp(kept) == (kept, None)


@pytest.mark.skipif(sys.platform == "win32", reason="macOS's box only; POSIX home paths")
def test_the_short_name_is_in_the_settings_folder_unless_that_is_under_private_or_too_long_for_a_socket(monkeypatch):
    """Xcode's icon renderer loses its files under /private, so the short name goes in ~/.harmonify/tmp when it fits."""
    monkeypatch.delenv("HARMONIFY_CONFIG_DIR")
    for home, root in (("/Users/me", "/Users/me/.harmonify/tmp"),
                       ("/Users/" + "u" * 26, "/Users/" + "u" * 26 + "/.harmonify/tmp"),  # 104 with a socket: fits
                       ("/Users/" + "u" * 27, "/private/tmp"),
                       ("/Users/" + "用" * 16, "/private/tmp"),  # 16 characters, 48 bytes: 126 with a socket
                       ("/private/tmp/pytest-of-u/home", "/private/tmp")):
        monkeypatch.setenv("HOME", home)
        assert box.short_root() == Path(root), home


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's box (Linux's has its own /tmp)")
def test_a_macos_box_runs_a_unix_socket_in_its_long_temp_folder(tmp_path):
    """A Unix socket in a macOS build box's deep TMPDIR works through short_temp's name, gone after the box.

    The name is read from the box's TMPDIR: other accounts' boxes make and remove theirs in /private/tmp meanwhile."""
    _need_box()
    deep = tmp_path / ("HarmonifyProjects/" + "A" * 40 + "_20261110-120000/harmonify-data/android-build/home/tmp")
    deep.mkdir(parents=True)
    policy = box.Policy(rw=(deep.parent,), env={"TMPDIR": str(deep), "PATH": "/usr/bin:/bin", "HOME": str(deep.parent)},
                        cwd=deep.parent)
    code, out = _run(policy, "echo \"tmp=$TMPDIR\"; /usr/bin/python3 -c 'import multiprocessing as m; "
                             "m.Manager().shutdown(); print(\"manager-ok\")'; /usr/bin/python3 -c 'import os, socket; "
                             "s = socket.socket(socket.AF_UNIX); s.bind(os.environ[\"TMPDIR\"] + \"/s.sock\"); "
                             "print(\"sock-ok\")'")
    assert code == 0 and "manager-ok" in out and "sock-ok" in out, out
    short = Path(next(x[4:] for x in out.splitlines() if x.startswith("tmp="))).parent
    assert short.parent == box.short_root() and short.name.startswith("hmfy-"), out
    for _ in range(50):  # the box's end removes it (proxy.after_exit's thread)
        if not os.path.lexists(short):
            break
        time.sleep(0.1)
    assert not os.path.lexists(short)
