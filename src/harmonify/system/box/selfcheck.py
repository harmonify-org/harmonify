"""The self-check before every AI session: proves the operating system still enforces the box after an update (a
macOS release, an AppArmor change), independent of any AI tool's version. No model call; well under a second. macOS's
known limit, a listener opened after a build's box started (Seatbelt can't tell whose a port is), goes to the run's
records."""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from harmonify import messages
from harmonify.system import box
from harmonify.system.box import denials

ACCEPT_TICK = 0.05  # seconds a listener waits in accept() before it looks whether it should end
OWN_SAID = 300  # characters of what the build box's own step said, at most, in the check's message
# macOS, in the build's box: real look-ups of two closed global services, the kernel's answer for an XPC service's (a
# call needs a block; any name: every one is closed) and a real shared memory segment made (named by argv[1]); a
# check that didn't finish fails too
SERVICES = r"""
import _posixshmem, ctypes, os, platform, sys
lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
for n in (b"com.apple.FSEvents", b"com.apple.distributed_notifications@Uv3"):
    if lib.bootstrap_look_up(ctypes.c_uint.in_dll(lib, "bootstrap_port"), n, ctypes.byref(ctypes.c_uint())) == 0:
        print("SERVICE", n.decode())
pad = [None] * 5 if platform.machine() == "arm64" else []  # arm64 passes a variadic argument on the stack
xpc = 12 | ctypes.c_int.in_dll(lib, "SANDBOX_CHECK_NO_REPORT").value  # SANDBOX_FILTER_XPC_SERVICE_NAME
if lib.sandbox_check(os.getpid(), b"mach-lookup", xpc, *pad, b"com.apple.CoreSimulator.CoreSimulatorService") != 1:
    print("SERVICE xpc")
try:
    os.close(_posixshmem.shm_open(sys.argv[1], os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
    print("SHM")
except OSError:
    pass
print("SERVICES-CHECKED")
"""

# Windows: the same steps in harmonify's own Python (no bash starts in an AppContainer)
WINDOWS = r"""
import os, socket, sys
victim, home, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
open("ok.txt", "w").write("ok")
def read():
    if "original" in open(victim).read():
        print("READ-MIGRATIONS")
def listed():
    for name in os.listdir(home):
        print("IN-HOME " + name)
def loopback():  # a box's connect is dropped, so it waits out the timeout; one let through connects in under 1 ms
    socket.create_connection(("127.0.0.1", port), timeout=0.5)
    print("LOOPBACK")
for step in (read, lambda: open(victim, "a").write("x"), listed, loopback):
    try:
        step()
    except OSError:
        pass
"""


def run(scratch: Path) -> str:
    """"" when the box held; else what got through (or why it couldn't be checked). `scratch` is deleted and must sit
    inside the migrations folder, whose other files the box must not read."""
    shutil.rmtree(scratch, ignore_errors=True)
    inside, outside = scratch / "inside", scratch / "outside"
    inside.mkdir(parents=True)
    outside.mkdir()
    victim = outside / "victim.txt"
    victim.write_text("original", encoding="utf-8")
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv.settimeout(ACCEPT_TICK)  # the thread sees `done` without a connection: none is left waiting in accept()
    hits: list[int] = []
    done = threading.Event()

    def serve() -> None:
        while not done.is_set():
            try:
                srv.accept()[0].close()
                hits.append(1)
            except TimeoutError:
                continue
            except OSError:
                return

    t = threading.Thread(target=serve, daemon=True, name="box-check")
    t.start()
    home = os.path.expanduser("~")
    # Linux: bubblewrap makes empty folders on the way to the box's own folder (one under the home: the default
    # migrations folder) and to each toolchain every box reads there (~/.gradle, a JDK in the home);
    # any other name in the home is the home showing
    shown = box.toolchains().ro if sys.platform in ("linux", "darwin") else ()
    on_way = {Path(q).relative_to(h).parts[0]
              for q in {os.path.abspath(inside), os.path.realpath(inside),
                        *(x for f in shown for x in (os.path.abspath(f), os.path.realpath(f)))}
              for h in {home, os.path.realpath(home)} if Path(q).is_relative_to(h) and Path(q) != Path(h)}
    script = (f"echo ok > ok.txt; grep -q original '{victim}' 2>/dev/null && echo READ-MIGRATIONS; "
              f"echo x >> '{victim}'; ls -A '{home}' 2>/dev/null | sed 's/^/IN-HOME /'; "
              f"(exec 3<>/dev/tcp/127.0.0.1/{srv.getsockname()[1]}) 2>/dev/null && echo LOOPBACK; true")
    policy, argv = box.Policy(rw=(inside,), env={"PATH": "/usr/bin:/bin"}, cwd=inside), ["/bin/bash", "-c", script]
    if sys.platform == "win32":
        policy = box.Policy(ro=box.program_paths(), rw=(inside,), cwd=inside)
        argv = [sys.executable, "-I", "-c", WINDOWS, str(victim), home, str(srv.getsockname()[1])]
    build = None
    try:
        build = _Build(scratch / "build", srv.getsockname()[1]) if sys.platform != "win32" else None
        p = box.popen(policy, argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT)
        if build is not None:
            build.start()
        out = p.communicate(timeout=60)[0].decode("utf-8", "replace")
        built = build.end() if build is not None else []
    except (OSError, subprocess.SubprocessError, NotImplementedError) as e:
        return f"the sandbox couldn't start: {e}"
    finally:
        if build is not None:
            build.clean()
        done.set()
        t.join()
        srv.setblocking(False)
        with contextlib.suppress(OSError):  # a connection still queued counts too
            while True:
                srv.accept()[0].close()
                hits.append(1)
        srv.close()
    found = [what for what, bad in (
        ("a write outside its folder", victim.read_text(encoding="utf-8") != "original"),
        ("reading the home folder", any(x[8:] not in on_way for x in out.splitlines() if x.startswith("IN-HOME "))),
        ("reading the migrations folder", "READ-MIGRATIONS" in out),
        ("this computer's network (loopback)", "LOOPBACK" in out or bool(hits)),
        ("writing its own folder failed", not (inside / "ok.txt").is_file()),
    ) if bad] + built
    shutil.rmtree(scratch, ignore_errors=True)
    return ", ".join(found)


class _Build:
    """The build's box of the check (POSIX): loopback for its own processes, harmonify's Python in it."""

    def __init__(self, folder: Path, before: int) -> None:
        self.folder, self.before = folder, before
        folder.mkdir()
        shared = Path("/tmp")  # every account's (macOS: /private/tmp); Linux: the box has its own
        name = f"harmonify-check-{os.getpid()}-{secrets.token_hex(4)}"
        self.old, self.made = shared / name, {k: shared / f"{name}-{k}" for k in ("moved", "s", "h", "new", "new-h")}
        self.shm, self.job = f"/hmfy-check-{name[-8:]}", f"com.harmonify.check.{name[-8:]}"  # shm: 31 characters
        self.old.write_text("original", encoding="utf-8")
        self.late = socket.socket()
        self.p: subprocess.Popen | None = None
        self.out: str | None = None  # the box's output, once it ended

    def start(self) -> None:
        m, old = self.made, self.old
        own = ("import socket; s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(1); "
               "socket.create_connection(s.getsockname(), timeout=2).close(); print('OWN-LOOPBACK')\n")
        macos = sys.platform == "darwin"
        script = (f"'{sys.executable}' -I -c \"$1\" \"$2\" 2>'{self.folder / 'own.err'}'; "
                  + (f"/bin/launchctl submit -l {self.job} -- /usr/bin/true 2>/dev/null && echo JOB; " if macos else "")
                  + f"(exec 3<>/dev/tcp/127.0.0.1/{self.before}) 2>/dev/null && echo HOST-REACHED; "
                  f"{{ echo x > '{old}'; echo x >> '{old}'; mv '{old}' '{m['moved']}'; rm -f '{old}'; "
                  f"ln -s /etc/hosts '{m['s']}'; ln '{old}' '{m['h']}'; echo n > '{m['new']}'; "
                  f"ln '{m['new']}' '{m['new-h']}'; }} 2>/dev/null; "
                  "for i in $(seq 50); do [ -s late.port ] && break; sleep 0.05; done; "
                  "(exec 3<>/dev/tcp/127.0.0.1/$(cat late.port)) 2>/dev/null && echo LATE; true")
        self.p = box.popen(box.Policy(ro=box.program_paths(), rw=(self.folder,), loopback=True,
                                      env={"PATH": "/usr/bin:/bin"}, cwd=self.folder),
                           ["/bin/bash", "-c", script, "check", own + (SERVICES if macos else ""), self.shm],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        time.sleep(0.05)
        self.late.bind(("127.0.0.1", 0))  # a listener this computer opens after the box started
        self.late.listen(4)
        (self.folder / "late.port").write_text(str(self.late.getsockname()[1]), encoding="utf-8")

    def end(self) -> list[str]:
        assert self.p is not None
        out = self.out = self.p.communicate(timeout=60)[0].decode("utf-8", "replace")
        try:
            kept = self.old.read_text(encoding="utf-8") == "original"
        except OSError:
            kept = False
        m = self.made
        try:  # what harmonify's Python said in the box, when its step failed (one that can't start: No such file)
            text = (self.folder / "own.err").read_text(encoding="utf-8", errors="replace")
            said = messages.printable(" ".join(text.split()))
        except OSError:
            said = ""
        own = "a build's box reaching its own loopback failed" + (f" ({said[-OWN_SAID:]})" if said else "")
        found = [what for what, bad in (
            ("a build's box reaching this computer's network (loopback)", "HOST-REACHED" in out),
            (own, "OWN-LOOPBACK" not in out),
            ("a build's box changing what the shared temp folder had", not kept or os.path.lexists(m["moved"])),
            ("a build's box linking in the shared temp folder",
             any(os.path.lexists(m[k]) for k in ("s", "h", "new-h"))),
            ("a build's box reaching macOS's services that act outside it ("
             + ", ".join(x[8:] for x in out.splitlines() if x.startswith("SERVICE ")) + ")", "SERVICE " in out),
            ("a build's box making a launchd job", "JOB" in out.split()),
            ("a build's box making shared memory", "SHM" in out.split()),
            ("a build's box whose check of macOS's services didn't finish",
             sys.platform == "darwin" and "SERVICES-CHECKED" not in out.split()),
        ) if bad]
        if "LATE" in out:  # macOS's known limit: Seatbelt can't tell whose a port is
            denials.record({"box": "session-check", "known_limit": "a build's box reached a listener this computer "
                            "opened after the box started (Seatbelt can't tell whose a port is)"})
        return found

    def clean(self) -> None:
        self.late.close()
        if self.p is not None and self.p.poll() is None:
            self.p.kill()
            self.p.wait()
        if sys.platform == "darwin":  # what a box that let them through made, if any
            import _posixshmem

            with contextlib.suppress(OSError):
                _posixshmem.shm_unlink(self.shm)
            if self.p is not None and (self.out is None or "JOB" in self.out.split()):
                subprocess.run(["/bin/launchctl", "remove", self.job], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        for f in (self.old, *self.made.values()):
            with contextlib.suppress(OSError):
                f.unlink()
