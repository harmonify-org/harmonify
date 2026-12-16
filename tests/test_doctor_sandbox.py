"""harmonify doctor's sandbox self-test: the box starts and holds, and doctor says so; a box that
can't start or lets something through is a ✗ with what to do."""

import pytest

from harmonify import doctor
from harmonify.system import box
from harmonify.system.box import selfcheck

from test_box import POPEN, _need_box

REAL_RUN = selfcheck.run  # conftest stands in "" for every test: this one runs the real check


def test_doctor_says_the_sandbox_holds_and_what_every_box_reads():
    (line,) = doctor._sandbox_self_test()
    assert line.mark == "ok" and "holds" in line.text and "toolchain folders" in line.note


def test_doctor_names_why_the_sandbox_cant_start_or_what_it_let_through(monkeypatch):
    monkeypatch.setattr(box, "available", lambda ai="": box.Availability(False, "bubblewrap", "it isn't installed",
                                                                   "sudo apt install bubblewrap"))
    (line,) = doctor._sandbox_self_test()
    assert (line.mark, line.fix) == ("fail", "sudo apt install bubblewrap") and "it isn't installed" in line.text
    monkeypatch.setattr(box, "available", lambda ai="": box.Availability(True, "bubblewrap"))
    monkeypatch.setattr(selfcheck, "run", lambda scratch: "a write outside its folders")
    (line,) = doctor._sandbox_self_test()
    assert line.mark == "fail" and "a write outside its folders" in line.text and "report this line" in line.fix


@pytest.mark.posix
def test_doctors_sandbox_check_runs_the_real_box(monkeypatch):
    monkeypatch.setattr(box, "popen", POPEN)
    monkeypatch.setattr(box, "available", lambda ai="": box._os().available())
    monkeypatch.setattr(selfcheck, "run", REAL_RUN)
    _need_box()
    (line,) = doctor._sandbox_self_test()
    assert line.mark == "ok", (line.text, line.fix)
