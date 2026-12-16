import ast
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import harmonify
from harmonify.system import files

windows = pytest.mark.windows

# A child that turns the empty folder argv[1] into a junction to argv[2] in place (FSCTL_SET_REPARSE_POINT on the
# folder itself, never a delete and re-create) and back, until argv[3] exists.
FLIPPER = r"""
import ctypes, os, struct, sys
from ctypes import wintypes
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.CreateFileW.restype = wintypes.HANDLE
k.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                          wintypes.DWORD, wintypes.HANDLE)
k.DeviceIoControl.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID,
                              wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID)
folder, target, stop = sys.argv[1:4]
sub, shown = ("\\??\\" + target).encode("utf-16-le"), target.encode("utf-16-le")
data = struct.pack("<HHHH", 0, len(sub), len(sub) + 2, len(shown)) + sub + b"\0\0" + shown + b"\0\0"
junction = struct.pack("<IHH", 0xA0000003, len(data), 0) + data
plain = struct.pack("<IHH", 0xA0000003, 0, 0)
n, flips = wintypes.DWORD(), 0
print("ready", flush=True)
while not os.path.exists(stop):
    h = k.CreateFileW(folder, 0x40000000, 7, None, 3, 0x02200000, None)
    if h in (None, wintypes.HANDLE(-1).value):
        continue
    if k.DeviceIoControl(h, 0x000900A4, junction, len(junction), None, 0, ctypes.byref(n), None):
        flips += 1
        k.DeviceIoControl(h, 0x000900AC, plain, len(plain), None, 0, ctypes.byref(n), None)
    k.CloseHandle(h)
print(flips)
"""


@windows
def test_open_in_refuses_junctions(tmp_path):
    import _winapi

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f").write_bytes(b"keep")
    _winapi.CreateJunction(str(outside), str(tmp_path / "folder"))
    (tmp_path / "real").mkdir()
    _winapi.CreateJunction(str(outside), str(tmp_path / "real" / "f"))
    for folder in (tmp_path / "folder", tmp_path / "real"):
        with pytest.raises(OSError):
            os.close(files.open_in(folder, "f", os.O_WRONLY | os.O_CREAT | os.O_TRUNC))
    assert (outside / "f").read_bytes() == b"keep"
    fd = files.open_in(tmp_path / "real", "g", os.O_WRONLY | os.O_CREAT | os.O_APPEND)  # a plain file still opens
    os.write(fd, b"a\n")
    os.close(fd)
    assert (tmp_path / "real" / "g").read_bytes() == b"a\n"  # binary: no line-ending translation


@windows
def test_open_in_survives_a_folder_turned_into_a_junction(tmp_path):
    """The folder is held, but an empty one can still be turned into a junction in place: no write ever lands
    outside and nothing there is truncated."""
    outside, folder, stop = tmp_path / "outside", tmp_path / "root" / "d", tmp_path / "stop"
    outside.mkdir()
    folder.mkdir(parents=True)
    (outside / "f").write_bytes(b"keep")
    flipper = subprocess.Popen([sys.executable, "-c", FLIPPER, str(folder), str(outside), str(stop)],
                               stdout=subprocess.PIPE, text=True)
    assert flipper.stdout.readline().strip() == "ready"  # flipping before the first open, however slow it starts
    landed = refused = through = 0
    inside = "\\\\?\\" + os.path.normcase(os.path.realpath(folder)) + "\\"
    try:
        for i in range(1000):
            try:
                fd = files.open_in(folder, "f" if i % 2 else "new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
            except OSError as e:
                refused += 1
                through += "reached through" in str(e)  # turned after the folder was held: the final-path check
                continue
            os.write(fd, b"x")
            os.close(fd)
            landed += 1
            for name in ("f", "new"):  # empty again, so the flipper can turn it again
                _delete_inside(folder / name, inside)
    finally:
        stop.touch()
        flips = int(flipper.communicate(timeout=30)[0].strip() or 0)
    print(f"landed {landed}, refused {refused} ({through} by the final-path check), flips {flips}")
    assert sorted(os.listdir(outside)) == ["f"] and (outside / "f").read_bytes() == b"keep"
    assert landed and flips


def _delete_inside(path, inside):
    """Deletes `path` only if it really is under `inside` (a plain unlink would follow the flipped junction)."""
    import ctypes
    from harmonify.system import win32

    try:
        h = win32._open(str(path), win32.DELETE | win32.FILE_READ_ATTRIBUTES, 7, win32.OPEN_EXISTING,
                        win32.FLAG_OPEN_REPARSE_POINT)
    except OSError:
        return
    try:
        if win32.final_path(h, path).startswith(inside):
            yes = ctypes.c_ubyte(1)
            win32.kernel32.SetFileInformationByHandle(h, win32.FILE_DISPOSITION_INFO, ctypes.byref(yes), 1)
    finally:
        win32.kernel32.CloseHandle(h)


@windows
def test_replace_while_another_program_reads_the_target(tmp_path):
    dst = tmp_path / "dst"
    dst.write_bytes(b"0")
    reader = subprocess.Popen([sys.executable, "-c", "import sys, time\nend = time.monotonic() + 8\n"
                               "while time.monotonic() < end:\n    try:\n        open(sys.argv[1], 'rb').read()\n"
                               "    except OSError:\n        pass  # mid-replace", str(dst)])
    try:
        time.sleep(0.5)
        for i in range(50):
            (tmp_path / "src").write_bytes(str(i).encode())
            files.replace(tmp_path / "src", dst)
    finally:
        reader.kill()
        reader.wait()
    assert dst.read_bytes() == b"49"



def test_replace_puts_a_folder_over_an_empty_one_only(tmp_path):
    """As POSIX's rename, on every OS: a folder replaces an empty folder; one with something in it stays, an error."""
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    (src / "f").write_bytes(b"1")
    dst.mkdir()
    files.replace(src, dst)
    assert (dst / "f").read_bytes() == b"1" and not src.exists()
    src.mkdir()
    (src / "g").write_bytes(b"2")
    with pytest.raises(OSError):
        files.replace(src, dst)
    assert (dst / "f").is_file() and (src / "g").is_file()


@windows
def test_appends_from_several_threads_never_overwrite(tmp_path):
    """Run records are appended from several threads (the loop, the relay, the phones): each write lands whole at the
    end of the file, as O_APPEND does on POSIX."""
    def writer(i):
        fd = files.open_in(tmp_path, "run.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND)
        try:
            for j in range(2000):
                os.write(fd, f"{i}-{j}".ljust(63).encode() + b"\n")
        finally:
            os.close(fd)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    lines = (tmp_path / "run.jsonl").read_bytes().splitlines()
    assert len(lines) == len(set(lines)) == 8000

def _link(target, at):
    """A link to the folder `target` at `at`: a junction on Windows (no privilege needed), else a symlink."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(at))
    else:
        at.symlink_to(target)


def test_remove_tree_unlinks_a_link_among_the_parents(tmp_path):
    """The agent plants .harmonify as a link to a folder outside: deleting .harmonify/tmp unlinks the link and leaves
    the target, its tmp/ included; a link at the leaf goes the same way."""
    outside, root = tmp_path / "outside", tmp_path / "work"
    (outside / "tmp").mkdir(parents=True)
    (outside / "tmp" / "f").write_text("kept")
    root.mkdir()
    _link(outside, root / ".harmonify")
    files.remove_tree(root, ".harmonify/tmp")
    assert not os.path.lexists(root / ".harmonify") and (outside / "tmp" / "f").read_text() == "kept"
    (root / ".harmonify").mkdir()
    _link(outside / "tmp", root / ".harmonify" / "tmp")
    files.remove_tree(root, ".harmonify/tmp")
    assert os.listdir(root / ".harmonify") == [] and (outside / "tmp" / "f").read_text() == "kept"


def test_windows_takes_only_name_surrogate_reparse_points_for_links():
    """OneDrive's Files On-Demand placeholders are reparse points too (Documents under OneDrive is common): only a
    symlink or junction tag is a link, else every delete in such a migrations folder would refuse."""
    from types import SimpleNamespace

    def st(tag, reparse=True):
        return SimpleNamespace(st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT if reparse else 0,
                               st_reparse_tag=tag)

    assert files._win_link(st(0xA000000C)) and files._win_link(st(0xA0000003))  # symlink, junction
    assert files._win_link(st(0xA000001D))  # IO_REPARSE_TAG_LX_SYMLINK: a WSL symlink
    assert not files._win_link(st(0x9000001A))  # IO_REPARSE_TAG_CLOUD_6: a OneDrive placeholder
    assert not files._win_link(st(0, reparse=False))


def test_remove_tree_refuses_a_link_root(tmp_path):
    """A link swapped in for the root deletes nothing in its target: an OSError naming the root."""
    outside, root = tmp_path / "outside", tmp_path / "migrated"
    (outside / "entry" / "build").mkdir(parents=True)
    (outside / "entry" / "build" / "f").write_text("kept")
    _link(outside, root)
    with pytest.raises(OSError) as e:
        files.remove_tree(root, "entry/build")
    assert e.value.filename == str(root) and (outside / "entry" / "build" / "f").read_text() == "kept"  # as shown
    assert "it is a link" in str(e.value)  # Linux says ENOTDIR for it: never a bare "Not a directory"
    assert os.path.lexists(root)  # the root's link is the caller's: left as it is


@windows
def test_remove_tree_deep_read_only_and_junctions(tmp_path):
    """A read-only file and folder, a path over 300 characters and a junction to an outside marker: all gone, the
    marker kept."""
    from harmonify.system import win32

    outside, top = tmp_path / "outside", tmp_path / "top"
    outside.mkdir()
    (outside / "marker").write_text("kept")
    deep = top / ("d" * 100) / ("e" * 100) / ("f" * 100)
    os.makedirs(win32.long_path(deep))
    with open(win32.long_path(deep / "a.kt"), "w") as f:
        f.write("x")
    assert len(str(deep / "a.kt")) > 300
    (top / "source").mkdir()
    (top / "source" / "Main.kt").write_text("x")
    for p in (top / "source" / "Main.kt", top / "source"):
        p.chmod(0o444)  # the read-only attribute
    _link(outside, top / "source2")
    files.remove_tree(top)
    assert not os.path.lexists(top) and (outside / "marker").read_text() == "kept"


def test_every_text_read_and_write_names_its_encoding():
    """Windows reads and writes text in its ANSI code page unless told otherwise: a file harmonify wrote in UTF-8 reads
    back garbled, and a character the code page lacks crashes the write. ruff's PLW1514 sees open() and only the Path
    calls it can type; this sees every read_text, write_text and text-mode subprocess call in src."""
    missing = []
    for path in Path(harmonify.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or any(k.arg == "encoding" for k in node.keywords):
                continue
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            text_mode = any(k.arg in ("text", "universal_newlines") and getattr(k.value, "value", None) is True
                            for k in node.keywords)
            if name in ("read_text", "write_text") or text_mode:
                missing.append(f"{path.relative_to(Path(harmonify.__file__).parent)}:{node.lineno}")
    assert not missing, missing


@pytest.mark.symlinks
def test_open_beneath_never_writes_through_a_planted_link(tmp_path):
    work, outside = tmp_path / "work", tmp_path / "outside"
    (work / "screenshots").mkdir(parents=True)
    outside.mkdir()
    (work / "screenshots/x").symlink_to(outside, target_is_directory=True)  # the agent's link to a folder outside the work folder
    (work / "app.json5").symlink_to(outside / "secret")
    for rel in ("screenshots/x/shot.png", "../outside/shot.png", "app.json5"):
        with pytest.raises(OSError):
            os.close(files.open_beneath(work, rel, os.O_WRONLY | os.O_CREAT))
    assert not list(outside.iterdir())
    os.close(files.open_beneath(work, "screenshots/new/shot.png", os.O_WRONLY | os.O_CREAT, make=True))
    assert (work / "screenshots/new/shot.png").is_file()


@windows
def test_open_beneath_holds_each_folder_against_a_swapped_junction(tmp_path):
    """A junction among the folders is refused; while the walk holds them, an intermediate one can't be renamed away
    to put a junction in its place."""
    import _winapi

    from harmonify.system import win32

    root, outside = tmp_path / "root", tmp_path / "outside"
    (root / "a" / "b" / "c").mkdir(parents=True)
    outside.mkdir()
    _winapi.CreateJunction(str(outside), str(root / "j"))
    with pytest.raises(OSError):
        os.close(files.open_beneath(root, "j/f", os.O_WRONLY | os.O_CREAT))
    with win32.held(root, ("a", "b", "c"), False) as (folder, real):
        # the middle one (the agent's swap of work\screenshots) and the last, which has nothing open below it
        for held in (root / "a" / "b", root / "a" / "b" / "c"):
            with pytest.raises(OSError):
                os.rename(held, tmp_path / "moved")
        os.close(win32.open_in(folder, "f", os.O_WRONLY | os.O_CREAT, under=real))
    assert not list(outside.iterdir()) and (root / "a" / "b" / "c" / "f").is_file()


def test_a_write_beneath_a_pinned_folder_is_on_disk_before_its_rename_and_keeps_the_callers_temp_name(
        tmp_path, monkeypatch):
    """atomic_write under the run's pin (records/migration.json) goes through replace_beneath on both OSes: its temp
    file is fsynced before the rename (else a power loss can leave the record zero-filled), and it carries the
    caller's prefix and suffix, so the caller's sweep finds a killed writer's leftover."""
    (tmp_path / "data/records").mkdir(parents=True)
    seen: list[tuple[str, object]] = []
    real_fsync, real_rename, real_replace = os.fsync, os.rename, files.replace
    monkeypatch.setattr(os, "fsync", lambda fd: seen.append(("fsync", stat.S_ISREG(os.fstat(fd).st_mode)))
                        or real_fsync(fd))
    monkeypatch.setattr(os, "rename", lambda a, b, **k: seen.append(("rename", os.path.basename(a)))
                        or real_rename(a, b, **k))
    monkeypatch.setattr(files, "replace", lambda a, b, *r: seen.append(("rename", os.path.basename(a)))
                        or real_replace(a, b, *r))
    with files.pinning(tmp_path / "data"):
        files.atomic_write(tmp_path / "data/records/migration.json", b"{}", mode=0o600, prefix="migration-tmp-",
                           suffix=".json")
    renames = [i for i, (k, _) in enumerate(seen) if k == "rename"]
    assert len(renames) == 1 and ("fsync", True) in seen[:renames[0]]
    name = seen[renames[0]][1]
    assert isinstance(name, str) and name.startswith("migration-tmp-") and name.endswith(".json")
    assert (tmp_path / "data/records/migration.json").read_bytes() == b"{}"


@pytest.mark.skipif(os.name == "nt", reason="FIFOs are POSIX")
def test_open_own_refuses_a_planted_fifo_without_hanging(tmp_path):
    """A FIFO planted at harmonify's own file in an AI-writable folder (build-output.txt, emulator.log) is refused at
    once, read by someone or not: harmonify neither hangs on the open nor writes into it."""
    (tmp_path / ".harmonify").mkdir()
    os.mkfifo(tmp_path / ".harmonify/emulator.log")
    with pytest.raises(OSError):  # no reader: ENXIO, never a wait for one
        files.open_own(tmp_path, ".harmonify/emulator.log", append=True)
    reader = os.open(tmp_path / ".harmonify/emulator.log", os.O_RDONLY | os.O_NONBLOCK)
    try:
        with pytest.raises(OSError):  # a reader there: opens, then refused as not a regular file
            files.open_own(tmp_path, ".harmonify/emulator.log", append=True)
    finally:
        os.close(reader)


@pytest.mark.symlinks
def test_through_links_finds_where_links_lead_without_going_through_them(tmp_path):
    """Chains, relative and absolute targets, a climb in a target and a dangling link end where realpath ends; a loop
    raises. On Windows 11 26H2 a standard user's own link can't be gone through (WinError 448): this is how harmonify
    still knows whether such a link stays in a project."""
    (tmp_path / "a/b").mkdir(parents=True)
    (tmp_path / "out").mkdir()
    links = {"a/rel": "b", "a/up": os.path.join(os.pardir, "out"), "a/abs": str(tmp_path / "out"), "a/hop": "rel",
             "a/gone": "nothing", "a/b/back": os.path.join(os.pardir, "hop")}
    for name, target in links.items():
        os.symlink(target, tmp_path / name, target_is_directory=True)
    real = os.path.realpath(tmp_path)
    for path, want in [("a/rel/x", "a/b/x"), ("a/up", "out"), ("a/abs/y", "out/y"), ("a/hop", "a/b"),
                       ("a/gone", "a/nothing"), ("a/b/back", "a/b")]:
        assert files.through_links(tmp_path / path) == os.path.join(real, *want.split("/")), path
    os.symlink("loop2", tmp_path / "loop1")
    os.symlink("loop1", tmp_path / "loop2")
    os.symlink(os.path.join(*[os.pardir] * (len(tmp_path.parts) + 2)), tmp_path / "past")
    for bad in ("loop1", "past"):  # a loop; a climb past the top (Windows refuses it: WinError 4392)
        with pytest.raises(OSError):
            files.through_links(tmp_path / bad)


def test_realpath_falls_back_only_on_an_untrusted_link(tmp_path, monkeypatch):
    """Windows: os.path.realpath (Path.resolve too) raising WinError 448 gives through_links' answer; any other error
    still raises."""
    import ntpath

    def refuse(winerror):
        def realpath(path, *args, **kwargs):
            e = OSError(22, "refused", str(path))
            e.winerror = winerror
            raise e
        return realpath

    for winerror, raises in ((448, False), (4392, True)):
        monkeypatch.setattr(ntpath, "realpath", refuse(winerror))
        files.follow_untrusted_links()
        if raises:
            with pytest.raises(OSError):
                ntpath.realpath(str(tmp_path))
        else:
            assert ntpath.realpath(str(tmp_path)) == files.through_links(tmp_path)


def test_read_beneath_gives_none_for_a_folder_and_keeps_no_descriptor(tmp_path):
    """A folder where a file is expected (the build-fix agent can make one named BUILD-JOURNAL.md in its copy) is
    "not a regular file", as the helper says: None, never an error out of the middle of a run, and nothing left
    open. A file beside it still reads."""
    import psutil

    (tmp_path / "BUILD-JOURNAL.md").mkdir()
    (tmp_path / "notes.txt").write_text("kept")
    me = psutil.Process()
    opened = me.num_fds() if hasattr(me, "num_fds") else None  # POSIX: Windows refuses the open itself
    for _ in range(20):
        assert files.read_beneath(tmp_path, "BUILD-JOURNAL.md", 100) is None
    assert opened is None or me.num_fds() == opened
    assert files.read_beneath(tmp_path, "notes.txt", 100) == b"kept"
    assert files.read_beneath(tmp_path, "notes.txt", 3) is None and files.read_beneath(tmp_path, "gone", 100) is None
