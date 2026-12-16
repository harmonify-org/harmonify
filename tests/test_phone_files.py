import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from types import SimpleNamespace

import pytest

from harmonify.agent.hmfy import phone_files
from harmonify.devices import matching, phone_state, put_records
from harmonify.devices.matching import Device
from harmonify.migration import phones

APP_NAME = "a'b\"c$d`e f é.json"  # what an app or a picker may name a file
# sh's stat takes -c, as the phones' (toybox) does: GNU's does, macOS's doesn't
STAT_C = os.name != "nt" and subprocess.run(["stat", "-c", "%s", "."], capture_output=True).returncode == 0


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A migration's work folder and harmonify-data; the HarmonyOS phone's shell, push and pull are `calls`."""
    data = tmp_path / "harmonify-data"
    (data / "records").mkdir(parents=True)
    (data / "records/run.jsonl").write_text(json.dumps({"t": "1", "type": "run-start"}) + "\n")
    w = data / "work"
    w.mkdir()
    monkeypatch.setattr(phone_files, "WORK", w)
    monkeypatch.setattr(phone_files, "DATA", data)
    monkeypatch.chdir(w)
    calls, answers, pushed = [], [], []

    def shell(line):
        calls.append(line)
        return answers.pop(0) if answers else ""

    def pull(remote, local):
        calls.append(("pull", remote, local))
        with open(local, "wb") as f:
            f.write(b"hello")
        return ""

    def push(local, remote):
        calls.append(("push", local, remote))
        pushed.append(put_records.entries())  # what was recorded when the push began
        return ""

    monkeypatch.setattr(phone_files, "_phone", lambda phone: (shell, push, pull, tmp_path / "phone.lock", "HM1"))
    return SimpleNamespace(path=w, calls=calls, answers=answers, pushed=pushed)


def _text(calls):
    return "\n".join(c if isinstance(c, str) else " ".join(c) for c in calls)


def test_names_reach_the_phone_only_as_octal(work, capsys):
    """An app's name or a picker's folder in a phone command would run as shell text."""
    work.answers += ["regular file 5\n", "regular file 5\n"]
    phone_files.get_file("harmonyos", [f"Download/{APP_NAME}"])
    for bad in ("'b", '"c', "$d", "`e", " f", "é"):
        assert bad not in _text(work.calls)
    assert put_records.at("p", f"{put_records.ROOTS['harmonyos']}/Download/{APP_NAME}") in work.calls[0]
    assert work.calls[2] == ("pull", f"{put_records.STAGING}/get", work.calls[2][2])  # the fixed staging file only
    local = capsys.readouterr().out.strip()
    assert open(local, "rb").read() == b"hello" and os.path.basename(local) == "a_b_c_d_e_f__.json"
    work.calls.clear()
    work.answers += ["regular file 5\n", "regular file 10485761\n"]  # it grew: measured again in staging
    with pytest.raises(SystemExit, match="grew"):
        phone_files.get_file("harmonyos", ["Download/b.json"])
    assert not [c for c in work.calls if c[0] == "pull"]
    with pytest.raises(SystemExit):  # a line separator would fake a line of the phone's output
        phone_files.get_file("harmonyos", ["Download/a\u2028HMFY_GONE"])
    with pytest.raises(SystemExit):  # so would a bidi override (format character)
        phone_files.get_file("harmonyos", ["Download/a\u202eb.json"])

    (work.path / "screenshots").mkdir()
    (work.path / "screenshots/backup.json").write_bytes(b"12345")
    work.calls.clear()
    work.answers += ["HMFY_NEW1\nHMFY_CHECKED\n", "HMFY_COPIED\n5\n"]
    phone_files.put_file("android", ["screenshots/backup.json", "Download/New $(x)"])
    assert "$(x)" not in _text(work.calls) and "screenshots" not in _text(work.calls)
    folder = f"{put_records.ROOTS['android']}/Download/New $(x)"
    assert put_records.entries() == [  # recorded before the push, the folder harmonify made too
        {"kind": "android", "serial": "HM1", "path": folder, "dir": True},
        {"kind": "android", "serial": "HM1", "path": f"{folder}/backup.json", "size": 5,
         "sha256": hashlib.sha256(b"12345").hexdigest()}]


def test_a_harmonyos_put_goes_straight_to_an_existing_plain_folder(work):
    """Its shell can't create files or folders in shared storage, so hdc sends there, and gets the path."""
    (work.path / "backup.json").write_bytes(b"12345")
    with pytest.raises(SystemExit, match="no spaces"):
        phone_files.put_file("harmonyos", ["backup.json", "Download/New folder"])
    work.answers += ["HMFY_NEW1\nHMFY_CHECKED\n"]
    with pytest.raises(SystemExit, match="hmfy mkdir"):
        phone_files.put_file("harmonyos", ["backup.json", "Download/Missing"])
    assert not [c for c in work.calls if c[0] == "push"] and put_records.entries() == []
    target = f"{put_records.ROOTS['harmonyos']}/Download/Backups/backup.json"
    work.answers += ["HMFY_CHECKED\n", f"5\n{hashlib.sha256(b'12345').hexdigest()}  {target}\n"]
    phone_files.put_file("harmonyos", ["backup.json", "Download/Backups"])
    assert work.calls[-2][::2] == ("push", target) and [e["path"] for e in put_records.entries()] == [target]


@pytest.mark.symlinks
def test_a_put_refuses_a_link_or_a_second_name(work, tmp_path):
    outside = tmp_path / "secret.json"
    outside.write_bytes(b"x")
    os.symlink(outside, work.path / "link.json")
    os.link(outside, work.path / "hard.json")
    for name in ("link.json", "hard.json"):
        with pytest.raises(SystemExit, match="refused"):
            phone_files.put_file("harmonyos", [name])
    assert work.calls == [] and put_records.entries() == []


@pytest.mark.symlinks
def test_a_get_never_writes_through_a_link_nor_over_a_file(work, tmp_path):
    (work.path / "phone-files/harmonyos").mkdir(parents=True)
    (work.path / "phone-files/harmonyos/b.json").write_bytes(b"before")
    os.symlink(tmp_path / "elsewhere", work.path / "phone-files/harmonyos/b.json.1")
    assert phone_files.save("harmonyos", "b.json", b"new").endswith("b.json.2")
    assert (work.path / "phone-files/harmonyos/b.json").read_bytes() == b"before" and not (tmp_path / "elsewhere").exists()
    (work.path / "phone-files/android").symlink_to(tmp_path)
    with pytest.raises(SystemExit, match="refused"):
        phone_files.save("android", "c.json", b"new")
    assert not (tmp_path / "c.json").exists()


@pytest.mark.parametrize("phone,name,host,ok", [
    ("harmonyos", "a b.txt", "linux", True), ("harmonyos", ".hidden.txt", "linux", True),
    ("harmonyos", "ünï.txt", "linux", True), ("harmonyos", "中文.txt", "linux", True),
    ("harmonyos", "-dash.txt", "linux", False), ("harmonyos", "it's.txt", "linux", False),
    ("harmonyos", "semi;colon.txt", "linux", False), ("harmonyos", " lead.txt", "linux", False),
    ("harmonyos", ".NoMedia", "linux", False), ("harmonyos", "a b.txt", "win32", False),
    ("harmonyos", "plain.txt", "darwin", True), ("harmonyos", "a b.txt", "darwin", True),
    ("harmonyos", ".hidden.txt", "darwin", True), ("harmonyos", "中文.txt", "darwin", True),
    ("harmonyos", "it's.txt", "darwin", False), ("android", "it's.txt", "linux", True),
    ("android", ".nomedia", "win32", False), ("android", "50%#?.txt", "linux", False)])
def test_harmonyos_put_names_per_host(phone, name, host, ok):
    assert (phone_files.put_name_refusal(phone, name, host) is None) == ok


def test_a_put_name_refusal_comes_before_any_phone_call(work):
    (work.path / "semi;colon.txt").write_bytes(b"x")
    with pytest.raises(SystemExit, match="refused"):  # on every host
        phone_files.put_file("harmonyos", ["semi;colon.txt"])
    assert work.calls == [] and put_records.entries() == []


@pytest.mark.parametrize("name", ["CON", "nul.txt", "com1.tar.gz", "LPT9.", "Aux"])
def test_a_windows_device_name_never_becomes_the_local_name(name):
    local = phone_files.local_name(name)
    assert phone_files.NAME.fullmatch(local)
    assert local.split(".")[0].upper() not in ("CON", "NUL", "COM1", "LPT9", "AUX")


def test_clean_up_leaves_what_changed_even_with_no_settings_record(monkeypatch):
    """With only phone-files.json entries the phone is still cleaned up; changed files and app-written folders stay."""
    root = put_records.ROOTS["android"]
    same, changed = b"same", b"mine"
    on_phone = {f"{root}/Download/a.json": same, f"{root}/Download/b.json": b"the app's",
                f"{root}/Backups/c.json": same, f"{root}/Download/r.json": same}
    put_records.add([{"kind": "android", "serial": "A1", "path": f"{root}/Backups", "dir": True}]
                    + [{"kind": "android", "serial": "A1", "path": p, "size": len(d), "sha256": hashlib.sha256(d).hexdigest()}
                       for p, d in ((f"{root}/Download/a.json", same), (f"{root}/Download/b.json", changed),
                                    # put, then replaced (put-file --replace) by a push that never landed
                                    (f"{root}/Download/r.json", same), (f"{root}/Download/r.json", changed))])

    def shell(device, line):
        path = bytes(int(o, 8) for o in line.split("'")[1].split("\\")[1:]).decode()
        if "rmdir" in line:
            return "HMFY_KEPT0" if any(p.startswith(path + "/") for p in on_phone) else "HMFY_GONE0"
        if "rm -f" in line:
            on_phone.pop(path)
            return "HMFY_GONE"
        d = on_phone[path]
        return f"{len(d)}\n{hashlib.sha256(d).hexdigest()}  {path}\n"

    monkeypatch.setattr(phone_state, "_shell", shell)
    monkeypatch.setattr(matching, "listed", lambda kind, **k: [Device("android", "A1", "device")])
    assert phone_state.entries() == []
    left = phones.restore_connected()[2]
    assert set(on_phone) == {f"{root}/Download/b.json", f"{root}/Backups/c.json"} and put_records.entries() == []
    put_records.add([{"kind": "android", "serial": "B2", "path": f"{root}/Download/d.json", "size": 1, "sha256": "0" * 64}])
    lines = phones.left_lines(left + phones.restore_connected()[2])  # B2 isn't connected: it is said, and stays
    assert len(lines) == 3 and f"{root}/Download/b.json" in lines[0] and f"{root}/Backups" in lines[1]
    assert "B2 may still be on it" in lines[2] and len(put_records.entries()) == 1


def test_clean_up_splits_a_phone_line_that_would_be_too_long(monkeypatch):
    """Clean-up splits long folder lists across phone lines, each well under Windows' command line limit."""
    root = put_records.ROOTS["android"]
    put_records.add([{"kind": "android", "serial": "A1", "path": f"{root}/{i}/" + "/".join(["a" * 255] * 3),
                      "dir": True} for i in range(10)])  # about 4,200 characters a folder
    lines = []
    monkeypatch.setattr(phone_state, "_shell", lambda device, line: lines.append(line) or "\n".join(
        re.findall(r"echo (HMFY_GONE\d+)", line)))
    assert put_records.clean_up([Device("android", "A1", "device")]) == [] and put_records.entries() == []
    assert len(lines) > 1 and max(len(line) for line in lines) < 24000


def test_the_run_limits(work):
    for _ in range(phone_files.MAX_GETS):
        phone_files._count("get")
    with pytest.raises(SystemExit, match="limit of 50 gets"):
        phone_files._count("get")  # a failed get counted too: it is counted before the phone is asked
    phone_files._count("put", phone_files.MAX_PUT_BYTES - 1)
    with pytest.raises(SystemExit, match="100 puts and 100 MB"):
        phone_files._count("put", 2)
    with open(phone_files.DATA / "records/run.jsonl", "a") as f:
        f.write(json.dumps({"t": "2", "type": "run-start"}) + "\n")
    phone_files._count("get")  # a new run starts the counts again


def test_without_a_fresh_run_start_no_phone_is_marked_and_old_marks_go(monkeypatch):
    """Without a fresh run-start record no phone is marked, and marking with the empty tag only removes older marks."""
    old = [{"t": "2026-10-28T12:00:00Z", "type": "run-start"}]
    assert put_records.fresh_tag(old, old) == ""
    assert put_records.fresh_tag(old, [*old, {"t": "2026-10-29T08:30:00Z", "type": "run-start"}]) == "20261029T083000Z"
    sent = []
    monkeypatch.setattr(phone_state, "_shell", lambda device, line: sent.append(line) or "HMFY_MARKED")
    assert put_records.mark(Device("android", "A1", "device"), "") is False
    assert sent == ["rm -f /data/local/tmp/hmfy_run_start_*"]


@pytest.mark.posix
def test_rm_folder_and_replace_pass_only_both_guards(tmp_path):
    """rm-folder deletes, and put-file --replace puts over an app's file, only in a folder made during the run."""
    def sh(line: str) -> str:
        return subprocess.run(["sh", "-c", line], capture_output=True, text=True).stdout

    def run(listed: str, old_file: bool) -> tuple[bool, str, str]:
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        root.mkdir()
        mark = root / "hmfy_run_start_x"
        mark.write_text(listed.format(root=root))
        os.utime(mark, (time.time() - 100,) * 2)
        folder = root / "Backups"
        folder.mkdir()
        (folder / "f.json").write_text("{}")
        if old_file:
            os.utime(folder / "f.json", (time.time() - 200,) * 2)
        made = sh(phone_files.made_line(str(folder / "f.json"), [str(folder)], str(mark)))
        out = sh(phone_files.rm_folder_line(str(folder), str(mark)))
        return folder.exists(), out, made

    assert run("{root}/BACKUPS/\n", False) == (True, "HMFY_EXISTED\n", "")  # listed (any case): kept
    # listed under another spelling of the same folder (the phones' storage ignores case and Unicode form): kept
    assert run("{root}/./Backups/\n", False) == (True, "HMFY_EXISTED\n", "")
    assert run("{root}/Other/\n", True) == (True, "HMFY_OLD\n", "")         # a file older than the marker: kept
    assert run("{root}/Other/\n", False) == (False, "HMFY_GONE\n", "HMFY_MADE\n")  # both guards pass: deleted
    # --replace: the second level made during the run is enough; never over a folder, never without the marker
    mark, level1 = tmp_path / "mark", tmp_path / "Download"
    mark.write_text(f"{level1}/\n")
    os.utime(mark, (time.time() - 100,) * 2)
    (level1 / "New/sub").mkdir(parents=True)
    (level1 / "New/f.json").write_text("{}")
    levels = [str(level1), str(level1 / "New")]
    assert sh(phone_files.made_line(str(level1 / "New/f.json"), levels, str(mark))) == "HMFY_MADE\n"
    assert sh(phone_files.made_line(str(level1 / "New/sub"), levels, str(mark))) == ""
    assert sh(phone_files.made_line(str(level1 / "New/f.json"), levels, str(tmp_path / "none"))) == ""


def test_rm_folder_builds_the_path_as_the_marker_lists_it(work, capsys):
    """`grep -Fix "$p/"` matches the marker's `ls -d` lines only for a path with no doubled or trailing `/`."""
    root = put_records.ROOTS["android"]
    for folder in ("Download/Backups", "Download/Backups/", "/Download/Backups"):
        work.answers.append("HMFY_GONE\n")
        phone_files.rm_folder("android", [folder])
    line = phone_files.rm_folder_line(f"{root}/Download/Backups", put_records.marker("1"))
    assert work.calls == [line] * 3
    assert capsys.readouterr().out == f"deleted: {root}/Download/Backups\n" * 3


def test_folder_refusals_come_before_any_phone_command(work):
    """Folder limits are checked before any phone command, keeping the longest line under Windows' 32,767 characters."""
    (work.path / "f.json").write_bytes(b"x")
    deep, deeper, long = "/".join(["a"] * 64), "/".join(["a"] * 65), "/".join(["a" * 255] * 4)  # long: 1,023 bytes
    for cmd, args in ((phone_files.put_file, ["f.json", deeper]), (phone_files.get_file, [f"{deeper}/f.json"]),
                      (phone_files.mkdir, [deeper]), (phone_files.rm_file, [f"{deeper}/f.json"]),
                      (phone_files.rm_folder, ["Download/a/b"]), (phone_files.put_file, ["f.json", long]),
                      (phone_files.get_file, [f"{long}/f.json"]), (phone_files.rm_file, [f"{long}/f.json"]),
                      (phone_files.mkdir, [f"{long}/b"]), (phone_files.mkdir, ["--help"]),
                      (phone_files.rm_folder, ["--help"]), (phone_files.get_file, ["-x/f.json"])):
        with pytest.raises(SystemExit, match="refused"):
            cmd("android", args)
    for folder in ("Download/New folder", "Download/CON", "Download/a."):
        with pytest.raises(SystemExit, match="refused"):
            phone_files.mkdir("harmonyos", [folder])
    assert work.calls == [] and put_records.entries() == []
    work.answers += ["HMFY_CHECKED\n", "HMFY_COPIED\n1\n"]
    phone_files.put_file("android", ["f.json", deep])
    assert [e["path"] for e in put_records.entries()] == [f"{put_records.ROOTS['android']}/{deep}/f.json"]
    # the longest line: --replace at 64 levels, the first two and the deepest (made by harmonify) as long as can be,
    # 1,024 bytes with the name; one byte more is refused
    folder = "/".join(["a" * 255, "b" * 255, *["c"] * 61, "d" * 255])
    (work.path / ("n" * 135)).write_bytes(b"x")
    with pytest.raises(SystemExit, match="1,024 bytes"):
        phone_files.put_file("android", ["n" * 135, folder])
    (work.path / ("n" * 134)).write_bytes(b"x")
    put_records.add([{"kind": "android", "serial": "HM1", "path": f"{put_records.ROOTS['android']}/{folder}",
                      "dir": True}])
    work.calls.clear()
    work.answers += ["HMFY_EXISTS\nHMFY_MADE\nHMFY_CHECKED\n", f"5\n{'0' * 64}  x\n", "HMFY_COPIED\n1\n"]
    phone_files.put_file("android", ["--replace", "n" * 134, folder])
    # under shell_text's budget (6,000 bytes as octal) as Windows' command line, well under its 32,767
    assert max(len(subprocess.list2cmdline(["adb", "shell", c])) for c in work.calls if isinstance(c, str)) < 24000


@pytest.mark.posix
@pytest.mark.parametrize("phone,name", [("android", APP_NAME), ("harmonyos", "Backups")])
def test_mkdir_records_each_new_level_first_and_the_run_end_removes_the_empty_ones(work, tmp_path, monkeypatch, phone,
                                                                                    name):
    """mkdir records each new level before making it, and the run's end removes the empty ones."""
    root = tmp_path / "storage"
    (root / "Download").mkdir(parents=True)
    monkeypatch.setitem(put_records.ROOTS, phone, str(root))
    recorded, calls, cut, nest = [], [], [], []

    def shell(line):
        calls.append(line)
        if "mkdir --" in line:
            recorded.append([e["path"] for e in put_records.entries()])
        if cut and "rm -f --" in line:
            return ""  # the connection is cut before the placeholders are removed
        return subprocess.run(["sh", "-c", line], capture_output=True, text=True).stdout

    def send(local, remote):
        assert os.listdir(local) == [phone_files.PLACEHOLDER]  # one level: a short path on this computer
        recorded.append([e["path"] for e in put_records.entries()])
        try:
            shutil.copytree(local, os.path.join(remote, os.path.basename(local)) if nest else remote)
        except OSError as e:
            return str(e)  # hdc says why, it doesn't fail

    monkeypatch.setattr(phone_files, "_phone", lambda p: (shell, send, None, tmp_path / "phone.lock", "HM1"))
    folder = f"Download/{name}/" + "/".join(["b"] * 62)  # 64 levels
    phone_files.mkdir(phone, [folder])
    made = [f"{root}/Download/{name}" + "/b" * i for i in range(63)]  # Download was there: not harmonify's
    placeholders = [f"{d}/{phone_files.PLACEHOLDER}" for d in made] if phone == "harmonyos" else []
    assert recorded[0] == made + placeholders and [e["path"] for e in put_records.entries()] == made
    assert (root / folder).is_dir() and not any((root / folder).iterdir())
    (root / f"Download/{name}/b/app.json").write_text("{}")  # an app wrote into the second level
    monkeypatch.setattr(phone_state, "_shell", lambda device, line: shell(line))
    device = Device(phone, "HM1", "Connected" if phone == "harmonyos" else "device")
    calls.clear()
    updates, real = [], put_records.config.update_file

    def update_file(*a, **k):
        updates.append(a)
        return real(*a, **k)

    monkeypatch.setattr(put_records.config, "update_file", update_file)
    left = put_records.clean_up([device])
    assert len(calls) == 1 and len(updates) == 1  # 63 folders: one phone call, one rewrite of the records
    # told once: the first level is left only because the second is
    assert [e["path"] for e in left] == [made[1]] and put_records.entries() == []
    assert not (root / f"Download/{name}/b/b").exists() and (root / "Download").is_dir()
    (root / "Download/app.txt").write_text("")  # a level that is a file is never "there" nor made
    for bad in ("Download/app.txt", "Download/app.txt/x"):
        with pytest.raises(SystemExit, match="is a file"):
            phone_files.mkdir(phone, [bad])
    assert put_records.entries() == []
    if phone == "harmonyos" and STAT_C:  # clean-up's file check uses stat -c
        cut.append(True)
        with pytest.raises(SystemExit, match="couldn't be made"):
            phone_files.mkdir(phone, ["Download/Cut/c"])
        cut.clear()
        assert put_records.clean_up([device]) == [] and not (root / "Download/Cut").exists()
        nest.append(True)  # an hdc that puts the folder inside the destination: never "made"
        with pytest.raises(SystemExit, match="couldn't be made"):
            phone_files.mkdir(phone, ["Download/A/B"])
        assert len(put_records.entries()) == 4  # both levels and their placeholders stay for clean-up


@pytest.mark.posix
@pytest.mark.skipif(not STAT_C, reason="the phone lines use stat -c")
def test_an_android_put_and_replace_in_sh(work, tmp_path, monkeypatch):
    """Android put and --replace work only in folders made this run, never delete an app's file, and expand no names."""
    root, mark = tmp_path / "storage", tmp_path / "mark_1"
    (root / "Download/Old").mkdir(parents=True)
    mark.write_text(f"{root}/Download/\n{root}/Download/Old/\n")  # the folders there at the run's start
    os.utime(mark, (time.time() - 100,) * 2)
    monkeypatch.setitem(put_records.ROOTS, "android", str(root))
    monkeypatch.setattr(put_records, "STAGING", str(tmp_path / "staging"))
    monkeypatch.setattr(put_records, "MARK", str(tmp_path / "mark_"))
    lands = [True]

    def shell(line):
        return subprocess.run(["sh", "-c", line], capture_output=True, text=True).stdout

    def push(local, remote):
        if lands[0]:
            shutil.copy(local, remote)

    monkeypatch.setattr(phone_files, "_phone", lambda p: (shell, push, None, tmp_path / "phone.lock", "HM1"))
    monkeypatch.setattr(phone_state, "_shell", lambda device, line: shell(line))

    def put(data: bytes, *args: str) -> None:
        (work.path / args[-2]).write_bytes(data)
        phone_files.put_file("android", list(args))

    new = "New 50% a\\b e\u0301 $(x) '"  # % and a backslash (printf syntax), an NFD letter, shell syntax
    put(b"one", "f.json", f"Download/{new}/a")  # its two folders made first
    put(b"two", "--replace", "f.json", f"Download/{new}/a")
    assert (root / f"Download/{new}/a/f.json").read_bytes() == b"two"
    phone_files.mkdir("android", ["Download/Old/Deep/x"])  # harmonify makes a third and a fourth level
    (root / "Download/Old/Third").mkdir()  # an app makes a third level
    for folder in (f"Download/{new}/a", "Download/Old/Third", "Download/Old/Deep/x"):
        (root / folder / "app.json").write_bytes(b"the app's")
    put(b"mine", "--replace", "app.json", f"Download/{new}/a")
    put(b"mine", "--replace", "app.json", "Download/Old/Deep/x")
    with pytest.raises(SystemExit, match="the user had"):
        put(b"mine", "--replace", "app.json", "Download/Old/Third")
    with pytest.raises(SystemExit, match="is a file"):
        put(b"mine", "f.json", "Download/Old/Third/app.json")
    assert [(root / f / "app.json").read_bytes() for f in (f"Download/{new}/a", "Download/Old/Deep/x",
                                                            "Download/Old/Third")] == [b"mine", b"mine", b"the app's"]
    (root / f"Download/{new}/b.json").write_bytes(b"the app's")
    lands[0] = False
    with pytest.raises(SystemExit, match="couldn't be put"):
        put(b"mine", "--replace", "b.json", f"Download/{new}")
    with pytest.raises(SystemExit, match="refused"):  # still the app's file
        phone_files.rm_file("android", [f"Download/{new}/b.json"])
    (root / f"Download/{new}/a/app.json").write_bytes(b"the app's")  # the app wrote its own contents back
    left = put_records.clean_up([Device("android", "HM1", "device")])
    assert [e["path"] for e in left] == [f"{root}/Download/{new}/a"] and put_records.entries() == []
    assert sorted(str(p.relative_to(root)) for p in root.rglob("*")) == sorted([
        "Download", "Download/Old", "Download/Old/Third", "Download/Old/Third/app.json", f"Download/{new}",
        f"Download/{new}/a", f"Download/{new}/a/app.json", f"Download/{new}/b.json"])


def test_replace_never_over_a_file_the_user_had(work):
    """--replace puts only over harmonify's unchanged put or an app's file in a folder made this run; else nothing."""
    (work.path / "b.json").write_bytes(b"new")
    target = f"{put_records.ROOTS['harmonyos']}/Download/b.json"
    work.answers.append("HMFY_EXISTS\nHMFY_CHECKED\n")
    with pytest.raises(SystemExit, match="already on the phone"):
        phone_files.put_file("harmonyos", ["b.json"])
    for answer in ("[Fail]Command too long\n", ""):  # no clear answer: never read as "no file there"
        for args in (["b.json"], ["--replace", "b.json"]):
            work.answers.append(answer)
            with pytest.raises(SystemExit, match="refused"):
                phone_files.put_file("harmonyos", args)
    with pytest.raises(SystemExit, match="usage"):  # --replace goes first: never a folder named --replace
        phone_files.put_file("android", ["b.json", "--replace"])
    work.answers += ["HMFY_EXISTS\nHMFY_CHECKED\n", f"3\n{'1' * 64}  {target}\n"]  # in Download, which the marker lists
    with pytest.raises(SystemExit, match="the user had"):
        phone_files.put_file("harmonyos", ["--replace", "b.json"])
    assert not [c for c in work.calls if c[0] == "push"] and put_records.entries() == []
    old_sum, new_sum = hashlib.sha256(b"old").hexdigest(), hashlib.sha256(b"new").hexdigest()
    old = {"kind": "harmonyos", "serial": "HM1", "path": target, "size": 3, "sha256": old_sum}
    put_records.add([old])
    work.answers += ["HMFY_EXISTS\nHMFY_CHECKED\n", f"3\n{'0' * 64}  {target}\n"]  # harmonify's put, changed since
    with pytest.raises(SystemExit, match="the user had"):
        phone_files.put_file("harmonyos", ["--replace", "b.json"])
    work.answers += ["HMFY_EXISTS\nHMFY_CHECKED\n", "[Fail]\n"]  # its hash: no clear answer, so not the user's
    with pytest.raises(SystemExit, match="wasn't clear"):
        phone_files.put_file("harmonyos", ["--replace", "b.json"])
    assert not [c for c in work.calls if c[0] == "push"] and put_records.entries() == [old]
    work.answers += ["HMFY_EXISTS\nHMFY_CHECKED\n", f"3\n{old_sum}  {target}\n", f"3\n{old_sum}  {target}\n"]
    with pytest.raises(SystemExit, match="couldn't be put"):  # the same size, but the send didn't land
        phone_files.put_file("harmonyos", ["--replace", "b.json"])
    new = {**old, "sha256": new_sum}
    assert work.calls[-2][::2] == ("push", target) and work.pushed[-1] == [old, new]  # recorded before the push
    work.answers += ["HMFY_EXISTS\nHMFY_CHECKED\n", f"3\n{old_sum}  {target}\n", f"3\n{new_sum}  {target}\n"]
    phone_files.put_file("harmonyos", ["--replace", "b.json"])
    assert work.calls[-2][::2] == ("push", target) and put_records.entries() == [old, new, new]
    android = f"{put_records.ROOTS['android']}/Download/Made/b.json"
    # an app's file in a folder made this run: recorded too, so a replace that never lands isn't blamed on the AI
    work.answers += ["HMFY_EXISTS\nHMFY_MADE\nHMFY_CHECKED\n", f"5\n{'2' * 64}  {android}\n", "HMFY_COPIED\n3\n"]
    phone_files.put_file("android", ["--replace", "b.json", "Download/Made"])
    assert put_records.entries()[-2:] == [{**new, "kind": "android", "path": android, "size": 5, "sha256": "2" * 64,
                                           "app": True}, {**new, "kind": "android", "path": android}]


def test_rm_file_deletes_only_a_file_harmonify_put(work, capsys):
    """rm-file deletes only a file still holding what harmonify put there, then forgets every record of it."""
    path = f"{put_records.ROOTS['android']}/Download/{APP_NAME}"
    with pytest.raises(SystemExit, match="refused"):  # the user's or an app's file
        phone_files.rm_file("android", [f"Download/{APP_NAME}"])
    assert work.calls == []
    puts = [{"kind": "android", "serial": "HM1", "path": path, "size": len(d), "sha256": hashlib.sha256(d).hexdigest()}
            for d in (b"put", b"replaced")]
    put_records.add(puts)
    work.answers.append(f"5\n{'0' * 64}  {path}\n")  # an app wrote it since
    with pytest.raises(SystemExit, match="refused"):
        phone_files.rm_file("android", [f"Download/{APP_NAME}"])
    assert put_records.entries() == puts
    work.answers += [f"3\n{puts[0]['sha256']}  {path}\n", "HMFY_GONE\n"]  # the replace never landed
    phone_files.rm_file("android", [f"Download/{APP_NAME}"])
    assert put_records.entries() == [] and "'b" not in _text(work.calls) and path in capsys.readouterr().out
