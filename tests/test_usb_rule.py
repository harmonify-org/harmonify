import subprocess

import pytest

from harmonify.system import usb


@pytest.mark.posix  # /bin/sh and udev
def test_the_rule_script_writes_exactly_the_rule_and_the_check_tells_it(tmp_path):
    """The admin script writes exactly the rule text, unexpanded, and reloads udev; the check accepts only that text."""
    path = tmp_path / "etc/udev/rules.d/70-harmonify.rules"
    assert not usb.rule_installed(path)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "udevadm").write_text('#!/bin/sh\necho "$@" >> "$0.calls"\n', encoding="utf-8")
    (bin_ / "udevadm").chmod(0o755)
    argv = usb.rule_argv(path)
    assert argv[2].count(usb.RULE) == 1 and "<<\"EOF\"\n" in argv[2]  # quoted: the shell expands nothing in it
    subprocess.run(argv, check=True, env={"PATH": f"{bin_}:/usr/bin:/bin"})
    assert path.read_text(encoding="utf-8") == usb.RULE and usb.rule_installed(path)
    assert not path.with_name(path.name + ".new").exists()
    assert (bin_ / "udevadm.calls").read_text(encoding="utf-8").splitlines() == [
        "control --reload-rules", "trigger --subsystem-match=usb --subsystem-match=misc"]
    path.write_text(usb.RULE.replace('"12d1"', '"12d2"'), encoding="utf-8")
    assert not usb.rule_installed(path)


def test_a_refused_replacement_keeps_the_record_of_a_file_left_in_place(tmp_path, monkeypatch):
    """When the rule isn't replaced, its record stays while a file is there, so uninstall still names it."""
    from harmonify import config
    from harmonify.setup import devices
    from harmonify.system import admin

    path = tmp_path / "70-harmonify.rules"
    monkeypatch.setattr(devices.sys, "platform", "linux")
    monkeypatch.setattr(usb, "RULE_PATH", path)
    monkeypatch.setattr(usb, "rule_installed", lambda: usb.RULE == (path.read_text(encoding="utf-8")
                                                                    if path.exists() else ""))
    monkeypatch.setattr(admin, "run_admin", lambda argv, why: admin.Result("refused", "sudo x"))
    for old, kept in (("# an older rule\n", True), (None, False)):
        if old is not None:
            path.write_text(old, encoding="utf-8")
        elif path.exists():
            path.unlink()
        assert devices._rule(9) is False
        assert any(c.get("what") == "udev_rule" for c in config.system_changes()) is kept
