"""Linux: bubblewrap. Reads by allowlist: the system and its toolchains (SYSTEM) read-only, then the policy's folders;
nothing else exists in the box, so private data elsewhere stays out as a class, and harmonify's own folders are hidden
even inside SYSTEM. bwrap starts with no environment: it is PID 1 inside, and its /proc/1/environ is readable there
(measured: it showed the caller's proxy login)."""

from __future__ import annotations

import contextlib
import errno
import functools
import json
import os
import platform
import re
import select
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable

from harmonify.system.box import LINUX_SYSTEM, Availability, LinkedFolder, Policy, link_chain, private_paths, program_paths, programs, proxy
from harmonify.system.box import opened as box_opened

# the system and its toolchains, read only: programs, libraries, settings, /opt's tools, the kernel's information
SYSTEM = LINUX_SYSTEM  # the finder's (box.toolchains)
OWN = ("/tmp", "/var/tmp", "/dev/shm")  # the box's own empty ones: nothing written there outlives it
# where a link in SYSTEM may lead and no box looks: homes, logs, the journal, crash dumps, mail, mounted disks
PRIVATE = ("/home", "/root", "/run/user", "/run/media", "/run/log", "/var/log", "/var/crash",
           "/var/lib/systemd/coredump", "/var/mail", "/var/spool", "/mnt", "/media", "/srv")
SMALL = 1000  # entries, at most, in a folder a link in SYSTEM leads to, for the box to show it
# system calls no box makes, as Flatpak's filter, refused with EPERM, by number: (keyctl, add_key, request_key, bpf,
# perf_event_open, userfaultfd, setns), ptrace (ATTACH, SEIZE), clone and unshare (CLONE_NEWUSER), ioctl (TIOCSTI,
# TIOCLINUX: typing into a terminal). clone3, whose flags a filter can't read, gets ENOSYS so the C library uses clone.
# x86_64 also takes i386's calls, and refuses x32's
AUDIT = {"x86_64": 0xC000003E, "i386": 0x40000003, "aarch64": 0xC00000B7}
CALLS = {"x86_64": ((250, 248, 249, 321, 298, 323, 308), 101, 56, 272, 16),
         "i386": ((288, 286, 287, 357, 336, 374, 346), 26, 120, 310, 54),
         "aarch64": ((219, 217, 218, 280, 241, 282, 268), 117, 220, 97, 29)}
KEYS = ("/proc/keys", "/proc/key-users")  # the keys this account's sessions hold, by name: empty in a box
SOCK = "/run/harmonify-proxy.sock"
PORT = 3128
MECHANISM = "bubblewrap"
INSTALL = ("install bubblewrap: sudo apt install bubblewrap (Debian, Ubuntu), sudo dnf install bubblewrap (Fedora), "
           "sudo pacman -S bubblewrap (Arch), sudo zypper install bubblewrap (openSUSE)")
SOCAT = ("install socat: sudo apt install socat (Debian, Ubuntu), sudo dnf install socat (Fedora), "
         "sudo pacman -S socat (Arch), sudo zypper install socat (openSUSE)")  # Claude Code's sandbox (box.available)
# Ubuntu 23.10 and later let only programs with an AppArmor profile make user namespaces
APPARMOR = ("allow bubblewrap to make its sandbox (Ubuntu limits user namespaces through AppArmor): "
            "printf 'abi <abi/4.0>,\\ninclude <tunables/global>\\nprofile bwrap {bwrap} flags=(unconfined) {{\\n"
            "  userns,\\n}}\\n' | sudo tee /etc/apparmor.d/bwrap && sudo systemctl reload apparmor")
USERNS = ("allow user namespaces: echo kernel.unprivileged_userns_clone=1 | sudo tee /etc/sysctl.d/90-userns.conf && "
          "sudo sysctl --system")


def _bwrap() -> str | None:
    return shutil.which("bwrap") or next((p for p in ("/usr/bin/bwrap", "/bin/bwrap") if os.access(p, os.X_OK)), None)


def _both(p: Path) -> list[str]:
    """`p` as written and as resolved (a link on the way: both names must work inside)."""
    return list(dict.fromkeys((os.path.abspath(p), os.path.realpath(p))))


@functools.cache
def seccomp() -> bytes | None:
    """The box's seccomp filter (CALLS above) as classic BPF for bwrap's --seccomp; None on a machine it has no
    numbers for. shortcut: x86_64 and arm64 only, add a machine's numbers when harmonify runs there."""
    arches = {"x86_64": ("x86_64", "i386"), "aarch64": ("aarch64",)}.get(platform.machine())
    if arches is None:
        return None
    ld, jeq, jge, jset, ret = 0x20, 0x15, 0x35, 0x45, 0x06
    allow, deny, nosys = 0x7FFF0000, 0x50000 | errno.EPERM, 0x50000 | errno.ENOSYS
    code: list[tuple] = [(ld, 0, 0, 4)]  # the calling ABI
    code += [(jeq, a, 0, AUDIT[a]) for a in arches]
    code.append((ret, 0, 0, deny))  # another ABI of this machine (32-bit ARM)
    for a in arches:
        refused, ptrace, clone, unshare, ioctl = CALLS[a]
        code += [a, (ld, 0, 0, 0)]  # the call's number
        code += [(jge, "deny", 0, 0x40000000)] if a == "x86_64" else []  # x32
        code += [(jeq, "deny", 0, n) for n in refused]
        code += [(jeq, "nosys", 0, 435), (jeq, "ptrace", 0, ptrace), (jeq, "flags", 0, clone),
                 (jeq, "flags", 0, unshare), (jeq, "ioctl", 0, ioctl), (ret, 0, 0, allow)]
    # the arguments' low 32 bits (all three ABIs are little-endian; the kernel reads an ioctl's request as 32 bits)
    code += ["ptrace", (ld, 0, 0, 16), (jeq, "deny", 0, 16), (jeq, "deny", 0, 0x4206), (ret, 0, 0, allow),
             "flags", (ld, 0, 0, 16), (jset, "deny", 0, 0x10000000), (ret, 0, 0, allow),
             "ioctl", (ld, 0, 0, 24), (jeq, "deny", 0, 0x5412), (jeq, "deny", 0, 0x541C), (ret, 0, 0, allow),
             "deny", (ret, 0, 0, deny), "nosys", (ret, 0, 0, nosys)]
    at, n = {}, 0
    for x in code:
        if isinstance(x, str):
            at[x] = n
        else:
            n += 1
    out, i = b"", 0
    for x in code:
        if isinstance(x, str):
            continue
        op, jt, jf, k = x
        i += 1
        out += struct.pack("=HBBI", op, at[jt] - i if isinstance(jt, str) else jt, jf, k)
    return out


def _filter_fd() -> int | None:
    """The filter in a pipe only this process holds, written whole (under 1 KB: within the pipe's buffer), for bwrap
    to read to its end."""
    prog = seccomp()
    if prog is None:
        return None
    r, w = os.pipe()
    try:
        os.write(w, prog)
    finally:
        os.close(w)
    return r


def _under(p: str, roots: Iterable[str]) -> bool:
    roots = tuple(roots)
    return p in roots or p.startswith(tuple(r.rstrip("/") + "/" for r in roots))


def _present() -> tuple[str, ...]:
    """What every box has: SYSTEM's folders as they are here, and its own temp folders, /proc and /dev."""
    return (*(d for d in SYSTEM if os.path.isdir(d) and not os.path.islink(d)), *OWN, "/proc", "/dev")


@functools.cache
def _leaving(top: str, present: tuple[str, ...]) -> tuple[str, ...]:
    """The links under `top` whose first step leads out of `present`, read once per process (/usr's 57,000 links:
    0.4 s). The first step is resolved by its text: the folder holding a link found this way is real, and a link
    further on is one of these too; a ".." after a name could pass a link, so that one counts as leaving."""
    found, todo, inside = [], [top], tuple(r + "/" for r in present)
    while todo:
        try:
            entries = os.scandir(todo.pop())
        except OSError:
            continue
        with entries:
            for e in entries:
                if e.is_dir(follow_symlinks=False):
                    todo.append(e.path)
                elif e.is_symlink():
                    try:
                        text = os.readlink(e.path)
                    except OSError:
                        continue
                    parts = text.split("/")
                    first = next((i for i, x in enumerate(parts) if x not in ("", ".", "..")), len(parts))
                    step = os.path.normpath(os.path.join(os.path.dirname(e.path), text))
                    if ".." in parts[first:] or not (step in present or step.startswith(inside)):
                        found.append(e.path)
    return tuple(found)


_chain = link_chain  # shared with the finder and Codex's own profile


def _plain(folder: str) -> bool:
    """A small folder of plain files (and folders and links): no socket, pipe or device a box could use."""
    n = 0
    try:
        for root, dirs, files in os.walk(folder):
            for name in dirs + files:
                n += 1
                if n > SMALL or stat.S_IFMT(os.lstat(os.path.join(root, name)).st_mode) not in (
                        stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK):
                    return False
    except OSError:
        return False
    return True


def _led_to(policy: Policy, hidden: list[str]) -> list[tuple[str, list[str]]]:
    """Where SYSTEM's links lead outside it, shown read-only (Ubuntu's /etc/resolv.conf into /run/systemd/resolve,
    NixOS's /etc into /nix/store): each link on the way, and the end itself, a file or a small folder of plain files
    (never a whole /run or /var/lib). Never what leads into private data or to a socket."""
    present = _present()
    shown = [os.path.realpath(p) for p in (*policy.ro, *policy.rw, *policy.ro_inside_rw)]
    private = (*hidden, *PRIVATE, os.path.realpath(os.path.expanduser("~")), *private_paths(policy),
               *(os.path.realpath(p) for p in policy.hidden))
    out: dict[str, list[str]] = {}
    todo = [d for d in present if d in SYSTEM and d != "/sys"]  # the kernel's links stay in /sys
    while todo:
        for link in _leaving(todo.pop(), present):
            got = _chain(link)
            if got is None:
                continue
            hops, end = got
            if any(_under(p, private) for p in (end, *(w for w, _ in hops))):
                continue
            if not _under(end, (*present, *shown, *out)):
                try:
                    kind = stat.S_IFMT(os.lstat(end).st_mode)
                except OSError:
                    continue
                if kind == stat.S_IFDIR and end.count("/") >= 3 and _plain(end):
                    todo.append(end)
                elif kind != stat.S_IFREG:
                    continue
                out[end] = ["--ro-bind-try", end, end]
            out |= {w: ["--symlink", t, w] for w, t in hops if not _under(w, (*present, *shown))}
    bound = [d for d, a in out.items() if a[0] != "--symlink"]  # a link inside a folder shown is there already
    return [(w, a) for w, a in out.items() if a[0] != "--symlink" or not _under(os.path.dirname(w), bound)]


def _program_links(mounts: list[tuple[str, list[str]]]) -> list[tuple[str, list[str]]]:
    """Each link on the way to harmonify's own Python as it starts (box.programs), where it is, when the box shows
    where the way ends: uv's venv names its interpreter through cpython-3.13, a folder link to cpython-3.13.13, and
    without that link the start fails (No such file). The links only, never the rest of the folders they're in. One
    already there (in a folder shown, or one of `mounts`' own) stays as it is, and so does any above a folder shown."""
    shown = [d for d, a in mounts if a[0] in ("--ro-bind", "--bind", "--ro-bind-try")]
    made = [d for d, a in mounts if a[0] != "--symlink"]  # binds, and the box's own empty folders
    there = {d for d, a in mounts if a[0] == "--symlink"}
    out: dict[str, list[str]] = {}
    for p in programs():
        got = _chain(str(p))
        if got is None or not _under(got[1], shown):
            continue
        # shortcut: a link above a folder made (a whole /home -> var/home) stays out, as binds go through it there;
        # show it once a program's way passes one such link outside every folder shown
        out |= {w: ["--symlink", t, w] for w, t in got[0]
                if w not in there and not _under(w, shown) and not any(_under(d, [w]) for d in made)}
    return list(out.items())


def _named_links(ro: list, binds: list[tuple[str, list[str]]],
                 mounts: list[tuple[str, list[str]]]) -> tuple[set[str], list[tuple[str, list[str]]]]:
    """A read-only folder named through links no other folder shown passes (fnm's PATH folder
    /run/user/<uid>/fnm_multishells/<id>/bin, <id> a link to node-versions/<v>/installation): those links where they
    are, and no bind at the name, so the links inside lead where they do unboxed (bin/npm -> ../lib/node_modules/...,
    the install bound at its own path). Returns the names to leave unbound, and the links."""
    dests = [d for d, _ in (*mounts, *binds)]
    bound = [d for d, a in (*mounts, *binds) if a[0] != "--tmpfs" and a[0] != "--symlink"]
    drop: set[str] = set()
    out: dict[str, list[str]] = {}
    for p in ro:
        w = os.path.abspath(p)
        got = _chain(w) if w != os.path.realpath(p) and os.path.exists(p) else None
        if not got or not got[0]:
            continue
        others = [d for d in dests if not _under(d, [w])]
        if any(_under(d, [h]) for h, _ in got[0] for d in others) or any(_under(h, bound) for h, _ in got[0]):
            # a link other folders pass (a whole /home -> var/home), SYSTEM's own (/bin -> usr/bin), or one inside a
            # folder shown, there already (uv's cpython-3.13 in its store: _through_link)
            continue
        drop.add(w)
        out |= {h: ["--symlink", t, h] for h, t in got[0]}
    return drop, list(out.items())


def _java_folder(policy: Policy) -> list[tuple[str, list[str]]]:
    """Java's own per-user folder (~/.java: its preferences, jshell's history), which Java finds by the account record,
    never HOME: the box's own .java in its HOME, shown at the account's ~/.java and made here; the account's own is
    never shown. Only for a HOME of the box's own (in its writable folders)."""
    import pwd

    home = policy.env.get("HOME", "")
    try:
        account = pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        return []
    root = next((Path(r) for r in policy.rw if os.path.isabs(home) and _under(os.path.realpath(home),
                                                                             [os.path.realpath(r)])), None)
    if root is None or os.path.realpath(home) == os.path.realpath(account):
        return []
    from harmonify.system import files

    try:  # with .userPrefs, as an account that ran Java has it: Java logs its making ("Created user preferences...")
        files.make_beneath(root, Path(os.path.realpath(home), ".java/.userPrefs").relative_to(os.path.realpath(root)))
    except OSError:  # a link on the way, or no room: Java's settings fail as before, nothing else is shown
        return []
    return [(os.path.join(account, ".java"), ["--bind", os.path.join(os.path.realpath(home), ".java"),
                                              os.path.join(account, ".java")])]


def _through_link(dest: str, shown: list[str]) -> bool:
    """`dest` is in a folder shown, with a link on its way below that folder (a link above it, /home -> var/home,
    is no such thing: each folder there keeps its own bind and rule)."""
    for s in shown:
        if s != dest and _under(dest, [s]):
            cur = s
            for part in Path(dest).relative_to(s).parts:
                cur = os.path.join(cur, part)
                if os.path.islink(cur):
                    return True
    return False


def args(policy: Policy, argv: list[str], bwrap: str, sock: str | None = None, filter_fd: int | None = None,
         opened: dict[str, tuple[int, int, str] | None] | None = None, want: dict[str, tuple[int, int]] | None = None,
         hold: list[str] | None = None) -> list[str]:
    """bwrap's whole command line for `argv` in a box of `policy` (`sock`: the fetch proxy's socket on this side;
    `filter_fd`: the seccomp filter's, passed to bwrap). `opened` (box.opened): an entry it names is bound from what
    was opened there (its real path then), or not at all when nothing was, and each place it is bound goes into
    `want` with what must be there (_checked); `hold` runs before `argv` (_held)."""
    a = [bwrap, "--die-with-parent", "--new-session", "--unshare-user", "--unshare-ipc", "--unshare-pid",
         "--unshare-uts", "--unshare-cgroup-try", "--unshare-net", "--dev", "/dev", "--proc", "/proc"]
    a += ["--seccomp", str(filter_fd)] if filter_fd is not None else []
    # (where, bwrap's arguments), applied parents first: a folder inside another keeps its own rule, whichever list
    # names it (a read-only Gradle distribution inside the writable Gradle home; harmonify's folders inside /opt)
    mounts = [(d, ["--symlink", os.readlink(d), d] if os.path.islink(d) else ["--ro-bind", d, d])
              for d in SYSTEM if os.path.lexists(d)]  # /bin -> usr/bin stays a link: the same names work inside
    mounts += [(d, ["--tmpfs", d]) for d in OWN]
    mounts += [(k, ["--ro-bind", "/dev/null", k]) for k in KEYS]
    # the home folder and harmonify's own folders (box.private_paths) where SYSTEM would show them (/opt, /etc)
    home = os.path.realpath(os.path.expanduser("~"))
    hide = [p for p in dict.fromkeys((home, *private_paths(policy)))
            if any(p.startswith(d + "/") for d in SYSTEM) and os.path.isdir(p) and not os.path.islink(p)]
    mounts += [(h, ["--tmpfs", h]) for h in hide]
    mounts += _led_to(policy, hide)
    ro = list(policy.ro)
    if sock is not None:  # the relay inside is harmonify's own Python
        mounts.append((SOCK, ["--ro-bind", sock, SOCK]))
        ro += program_paths()
    opened = opened or {}
    found: dict[str, tuple[int, int]] = {}  # where an opened entry is bound: what must be there
    binds = []
    for flag, paths in (("--ro-bind", ro), ("--bind", policy.rw), ("--ro-bind", policy.ro_inside_rw)):
        for p in paths:
            if (name := os.path.abspath(p)) not in opened:
                binds += [(dest, [flag, os.path.realpath(p), dest]) for dest in _both(p) if os.path.exists(p)]
            elif got := opened[name]:
                binds += [(dest, [flag, got[2], dest]) for dest in dict.fromkeys((name, got[2]))]
                found |= {dest: (got[0], got[1]) for dest in (name, got[2])}
    # one bind per place, the last list's (as when both were mounted, the later on top): a covered one would be a
    # second mount there that _checked can't see
    binds = list({d: (d, x) for d, x in binds}.values())
    shown = [d for d, a in (*mounts, *binds) if a[0] in ("--ro-bind", "--bind")]
    unbound, links = _named_links(ro, binds, mounts)
    # a path named through a link inside a folder shown (uv's cpython-3.13 -> cpython-3.13.13 in its store, as a PATH
    # folder names it): that link is there already, and bwrap can't mount on it; its real path is bound too. An opened
    # one had none on its way (box.opened): always bound, and checked (_checked), never judged by a later look-up
    mounts += [(d, a) for d, a in binds if d in found or d == a[1] or not (_through_link(d, shown) or d in unbound)]
    mounts += links
    mounts += _program_links(mounts) + _java_folder(policy)
    masked = []
    # a hidden path named through a link the box shows as a link (fnm's fnm_multishells/<id>): hidden at its real path,
    # where that link leads (bwrap can't mount at the name before the link's end is there)
    links = [d for d, a in mounts if a[0] == "--symlink"]
    for p in policy.hidden:
        names = [d for d in _both(p) if d == os.path.realpath(p) or not _under(d, links)]
        if os.path.isdir(p):
            masked += names
            mounts += [(d, ["--tmpfs", d]) for d in names]
        elif os.path.lexists(p):
            mounts += [(d, ["--ro-bind", "/dev/null", d]) for d in names]
    for _, x in sorted(mounts, key=lambda m: m[0].count("/")):  # stable: at one depth, the order above
        a += x
    if want is not None:
        want |= {d: found[d] for d, x in mounts if d in found and x[0] in ("--bind", "--ro-bind")}
    a.append("--clearenv")
    for k, v in environment(policy, fetch=sock is not None).items():
        a += ["--setenv", k, v]
    # the hidden folders stay empty and read-only (one the policy itself binds there keeps its own rule), and so does
    # the box's root: bwrap's own empty one, which shows only what is bound into it
    bound = {d for d, x in mounts if x[0] != "--tmpfs"}
    a += [x for h in ["/", *(h for h in hide if h not in bound), *masked] for x in ("--remount-ro", h)]
    a += ["--chdir", str(policy.cwd), "--", *(hold or ())]
    if sock is not None:
        a += [sys.executable, "-I", "-m", "harmonify.system.box.bridge", SOCK, str(PORT), "--"]
    return a + argv


def environment(policy: Policy, fetch: bool | None = None) -> dict[str, str]:
    """The box's whole environment: the policy's, and in a fetch box the relay inside as its proxy, uppercase only:
    with a lowercase one too, ohpm sends its CONNECT through the proxy."""
    env = dict(policy.env)
    if (policy.net == "fetch") if fetch is None else fetch:
        env |= {"HTTPS_PROXY": f"http://127.0.0.1:{PORT}", "HTTP_PROXY": f"http://127.0.0.1:{PORT}"}
    return env


def _held(ready: int, go: int) -> list[str]:
    """What a box runs before its command when harmonify checks it (_start): it says its folders are in place (a byte
    on `ready`), waits for harmonify's go (a line on `go`; none: it ends, 125), then becomes the command, so nothing
    the command runs starts before the check. Its pipes by /proc/self/fd: dash's redirections take one digit."""
    return ["/bin/sh", "-c", f'printf x > /proc/self/fd/{ready} && read -r x < /proc/self/fd/{go} || exit 125; '
            'exec "$@"', "sh"]


def _checked(pid: int, want: dict[str, tuple[int, int]]) -> str:
    """"" when, in the held box of `pid`, each place in `want` is a distinct mount of its own of the very file or
    folder harmonify opened for it (device, inode); else the first place that isn't. bwrap binds by name, so a link or
    folder swapped in where the AI writes, between harmonify's opening and bwrap's bind, would otherwise go unseen."""
    points: dict[int, str] = {}
    for line in Path(f"/proc/{pid}/mountinfo").read_bytes().splitlines():
        f = line.split(b" ")
        points[int(f[0])] = os.fsdecode(re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), f[4]))
    seen: set[int] = set()
    for dest, obj in want.items():
        try:
            fd = os.open(f"/proc/{pid}/root", os.O_PATH | os.O_DIRECTORY)
            try:
                for part in Path(dest).parts[1:]:  # no link followed: one there leaves no mount of its own
                    nxt = os.open(part, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = nxt
                st = os.fstat(fd)
                info = Path(f"/proc/self/fdinfo/{fd}").read_text(encoding="ascii").splitlines()
                mnt = int(next(x.split()[1] for x in info if x.startswith("mnt_id:")))
            finally:
                os.close(fd)
        except (OSError, StopIteration, ValueError):
            return dest
        if (st.st_dev, st.st_ino) != obj or points.get(mnt) != dest or mnt in seen:
            return dest
        seen.add(mnt)
    return ""


def _wait(fd: int, end: float) -> bytes:
    """What `fd` gives next, b"" at its end; OSError past `end` (time.monotonic)."""
    if not select.select([fd], [], [], max(0.0, end - time.monotonic()))[0]:
        raise OSError("harmonify's sandbox didn't start in time")
    return os.read(fd, 4096)


def _start(policy: Policy, argv: list[str], bwrap: str, sock: str | None, fd: int | None,
           opened: dict[str, tuple[int, int, str] | None], start: Any, kw: dict) -> subprocess.Popen:
    """bwrap with the box of `policy`. One that binds what box.opened opened is held before its command (_held)
    until its mounts are checked (_checked): a mismatch ends it, LinkedFolder. The check is harmonify's own, so it
    holds with every bubblewrap (its own --bind-fd is 0.10's and binds by name too)."""
    if not any(opened.values()):
        return start(args(policy, argv, bwrap, sock, fd), env=_starter(), **kw)
    info, ready, go = os.pipe(), os.pipe(), os.pipe()
    want: dict[str, tuple[int, int]] = {}
    a = args(policy, argv, bwrap, sock, fd, opened, want, _held(ready[1], go[0]))
    a[1:1] = ["--info-fd", str(info[1])]
    try:
        p = start(a, env=_starter(), **kw | {"pass_fds": (*kw.get("pass_fds", ()), info[1], ready[1], go[0])})
    except BaseException:
        for x in (*info, *ready, *go):
            os.close(x)
        raise
    for x in (info[1], ready[1], go[0]):
        os.close(x)
    try:
        end, data, pid = time.monotonic() + 60, b"", 0
        while not pid and (chunk := _wait(info[0], end)):  # bwrap's --info-fd: the box's first process
            data += chunk
            with contextlib.suppress(ValueError, KeyError):
                pid = int(json.loads(data)["child-pid"])
        if pid and _wait(ready[0], end) == b"x":  # else bwrap ended before the box's command: its error stays its own
            if bad := _checked(pid, want):
                raise LinkedFolder(f"{bad} changed while harmonify's sandbox started (a link, or another folder, put "
                                   "there where the AI can write): the box didn't start")
            os.write(go[1], b"\n")
    except BaseException:
        p.kill()
        p.wait()
        raise
    finally:
        for x in (info[0], ready[0], go[1]):
            os.close(x)
    return p


@functools.cache
def available() -> Availability:
    """Starts an empty box with every namespace a real one uses."""
    bwrap = _bwrap()
    if bwrap is None:
        return Availability(False, MECHANISM, "bubblewrap (bwrap) isn't installed", INSTALL)
    fd = _filter_fd()
    try:
        r = subprocess.run(args(Policy(), ["/bin/true"], bwrap, filter_fd=fd), env={}, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                           pass_fds=() if fd is None else (fd,))
    except (OSError, subprocess.TimeoutExpired) as e:
        return Availability(False, MECHANISM, f"bubblewrap couldn't start: {e}", INSTALL)
    finally:
        if fd is not None:
            os.close(fd)
    if r.returncode == 0:
        return Availability(True, MECHANISM)
    said = (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1][:300]
    if _read("/proc/sys/kernel/apparmor_restrict_unprivileged_userns") == "1":
        fix = APPARMOR.format(bwrap=os.path.realpath(bwrap))
    elif _read("/proc/sys/kernel/unprivileged_userns_clone") == "0" or _read("/proc/sys/user/max_user_namespaces") == "0":
        fix = USERNS
    else:
        fix = ""
    return Availability(False, MECHANISM, f"bubblewrap can't make its sandbox here: {said}", fix)


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _starter() -> dict[str, str]:
    """bwrap's own environment: only what a run's unit starter (systemd-run --user) needs to reach the user's
    service manager; none of it a secret, and the box itself gets the policy's only (--clearenv)."""
    return {k: os.environ[k] for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS") if k in os.environ}


def popen(policy: Policy, argv: list[str], *, start: Any = subprocess.Popen, **kw: Any) -> subprocess.Popen:
    bwrap = _bwrap()
    if bwrap is None:
        raise OSError(INSTALL)
    fd = _filter_fd()
    if fd is not None:
        kw["pass_fds"] = (*kw.get("pass_fds", ()), fd)
    try:
        return _popen(policy, argv, bwrap, fd, start, kw)
    finally:
        if fd is not None:
            os.close(fd)


def _popen(policy: Policy, argv: list[str], bwrap: str, fd: int | None, start: Any, kw: dict) -> subprocess.Popen:
    opened = box_opened(policy)
    if policy.net != "fetch":
        return _start(policy, argv, bwrap, None, fd, opened, start, kw)
    # mode 700; a Unix socket's path must stay under 108 bytes
    short = next((d for d in (os.environ.get("XDG_RUNTIME_DIR", ""), tempfile.gettempdir(), "/tmp")
                  if d and len(d) < 60 and os.path.isdir(d)), "/tmp")
    folder = tempfile.mkdtemp(prefix="harmonify-box-", dir=short)
    server = proxy.Server(policy.hosts, unix=Path(folder) / "proxy.sock").start()
    try:
        p = _start(policy, argv, bwrap, str(server.address), fd, opened, start, kw)
    except BaseException:
        _end(server, folder)
        raise
    p.box_proxy = server  # type: ignore[attr-defined]  # its lines say what the fetch reached and what it was refused
    proxy.after_exit(p, lambda: _end(server, folder))
    return p


def _end(server: proxy.Server, folder: str) -> None:
    server.close()
    shutil.rmtree(folder, ignore_errors=True)

