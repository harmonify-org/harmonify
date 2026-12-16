import json
import os
import time
import zipfile
from pathlib import Path

import pytest

from harmonify import signing
from harmonify.signing import Signer


def make_hap(path, module):
    with zipfile.ZipFile(path, "w") as zf:
        if module is not None:
            zf.writestr("module.json", module)
    return path


def test_argfile_password_literal(tmp_path, hap_tool):
    for i, pw in enumerate(['pa ss"wo\\rd#1', "it's $HOME *", "şifreĞü-密码12", "@other.txt"]):
        ks = tmp_path / f"ks{i}.p12"
        hap_tool("generate-keypair", "-keyAlias", "a", "-keyPwd", pw, "-keyAlg", "ECC", "-keySize", "NIST-P-256",
                 "-keystoreFile", ks, "-keystorePwd", pw)
        assert isinstance(signing.key_public(ks, "a", pw, pw), bytes), pw
        assert isinstance(signing.key_public(ks, "a", pw + "x", pw + "x"), signing.Trouble), pw


def test_sign_minimal_hap(tmp_path, signing_chain):
    c = signing_chain
    module = {"app": {"bundleName": c.bundle}, "module": {"name": "entry", "type": "entry"}}
    unsigned = make_hap(tmp_path / "entry-unsigned.hap", json.dumps(module))
    with signing.private_dir() as d:
        ok, text = signing.sign(Signer(c.alias, c.cert, c.keystore, c.profile, c.pwd, c.pwd), unsigned, d / "a.hap")
        assert ok, text
        assert os.listdir(d) == ["a.hap"]  # the argument file is gone
        # a key named as its maker wrote it, which Java lists in lower case (DevEco CLI's "debugKey")
        capital = Signer(c.alias.capitalize(), c.cert, c.keystore, c.profile, c.pwd, c.pwd)
        assert c.alias.capitalize() != c.alias and signing.sign(capital, unsigned, d / "c.hap")[0]
        (d / "c.hap").unlink()
        bad = Signer(c.alias, c.cert, c.keystore, c.profile, "bad-pass-123", "bad-pass-123")
        ok, text = signing.sign(bad, unsigned, d / "b.hap")
        assert not ok and "bad-pass-123" not in text


def test_hap_bundle(tmp_path):
    assert signing.hap_bundle(make_hap(tmp_path / "a.hap", '{"app":{"bundleName":"com.a.b"}}')) == "com.a.b"
    big = json.dumps({"app": {"bundleName": "com.a.b"}, "pad": "x" * 2_000_000})
    assert signing.hap_bundle(make_hap(tmp_path / "b.hap", big)) is None
    assert signing.hap_bundle(make_hap(tmp_path / "c.hap", None)) is None


def test_hap_reader_survives_hostile_files(tmp_path):
    deep = '{"app":' * 100_000
    assert signing.hap_bundle(make_hap(tmp_path / "deep.hap", deep)) is None


def test_mask():
    assert signing.mask("x secret12 y abc", ["secret12", "abc"]) == "x ****** y abc"


@pytest.mark.symlinks
@pytest.mark.posix  # the runtime folder and the owner by uid; Windows: test_windows_sweep_in_the_signing_folder
def test_sweep_removes_only_own_real_dirs(tmp_path):
    run = tmp_path / "run"
    old, new, other = run / "harmonify-sign-x", run / "harmonify-sign-new", tmp_path / "other"
    for d in (old, new, other):
        d.mkdir()
    (other / "keep").write_text("k")
    hour_ago = time.time() - 7200
    os.utime(old, (hour_ago, hour_ago))
    os.utime(other, (hour_ago, hour_ago))
    link = run / "harmonify-sign-link"
    link.symlink_to(other)
    os.utime(link, (hour_ago, hour_ago), follow_symlinks=False)
    assert signing.sweep_leftovers() == 1
    assert not old.exists() and new.is_dir()
    assert link.is_symlink() and (other / "keep").is_file()


@pytest.mark.windows
def test_windows_sweep_in_the_signing_folder():
    """On Windows the sweep keeps Linux's rules inside the signing folder: only harmonify's old prefixed folders go."""
    with signing.private_dir() as d:
        assert d.parent == signing.signing_dir()
    parent = signing.signing_dir()
    old, new, file = parent / "harmonify-sign-x", parent / "harmonify-sign-new", parent / "harmonify-sign-notes.txt"
    old.mkdir()
    new.mkdir()
    file.write_text("the user's")
    hour_ago = time.time() - 7200
    for p in (old, file):
        os.utime(p, (hour_ago, hour_ago))
    assert signing.sweep_leftovers() == 1
    assert not old.exists() and new.is_dir() and file.read_text() == "the user's"


def test_a_killed_runs_hap_folder_is_swept():
    """A HAP a killed install left is up to 2 GB on disk."""
    with signing.hap_dir() as d:
        assert d.parent == signing.signing_dir() / signing.HAPS
    old = signing.signing_dir() / signing.HAPS / "harmonify-sign-old"
    old.mkdir()
    os.utime(old, (time.time() - 7200, time.time() - 7200))
    assert signing.sweep_leftovers() >= 1 and not old.exists()


def test_signer_repr_hides_passwords(tmp_path):
    p = tmp_path / "x"
    assert "pw-secret-1" not in repr(Signer("a", p, p, p, "pw-secret-1", "pw-secret-1"))


def test_jvm_keeps_command_line_private(tmp_path, monkeypatch):
    """The JVM copies its expanded command line (passwords) into perf data, crash logs and core dumps."""
    seen = {}

    def fake_run(argv, **kw):
        seen["cwd"], seen["args"] = kw.get("cwd"), (tmp_path / "args.txt").read_bytes()
        return signing.subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(signing.subprocess, "run", fake_run)
    top = Path(tmp_path.anchor)  # absolute on this OS
    config = {"java_home": str(top / "jdk"), "harmonyos_tools_dir": str(top / "t")}  # set: need not exist
    (signing.config.config_dir() / "config.json").write_text(json.dumps(config))
    signing.run_tool(["generate-csr"], tmp_path, [])
    assert seen["cwd"] == tmp_path
    for flag in ("-XX:-UsePerfData", "-XX:-CreateCoredumpOnCrash", f"-XX:ErrorFile={tmp_path}/hs_err_%p.log"):
        assert signing.argfile([flag]) in seen["args"]  # one argument, escaped as Java reads it
    seen.clear()  # a line break would split an argument file line into more arguments: refused, nothing started
    assert signing.run_tool(["verify-profile", "-inFile", "a\n-outFile"], tmp_path, [])[0] == 2 and not seen


def test_notes_survive_the_next_screen_in_a_frame(monkeypatch):
    """In setup's frame, a wrong password's line is a note the next secret screen shows, not a print it wipes."""
    from harmonify import terminal
    from harmonify.cli import signing_flow

    seen = []
    answers = iter(["bad", "good"])

    def secret(prompt, **k):
        seen.append([n[0] for n in terminal._take_notes()])
        return next(answers)

    monkeypatch.setattr(terminal, "secret", secret)
    with terminal.framed("H", "Esc"):
        got = signing_flow._password("pwd", lambda p: p if p == "good" else signing.Trouble("keystore_password"),
                                     "WRONG LINE")
    assert got == ("good", "good") and seen == [[], ["WRONG LINE"]]
