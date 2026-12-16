"""harmonify format NAME: a finished migration's project gets the formatted files its build copy proved,
and nothing else. The formatter and the build are test_formatter's stand-ins, on test_install's migrations."""

import pytest

from harmonify.cli import format as format_command
from harmonify.cli import install
from harmonify.messages import t
from harmonify.migration import finish
from harmonify.toolchain import formatter

from test_formatter import (CLEAN, HOME, KEPT, ORDER, PAGES, PLAIN, READABLE, Compiler, arrows, errors, no_reply,
                            reformat)
from test_install import Cmd, _stopped, _tree

CART = f"{PAGES}/Cart.ets"
SAVED = "struct Cart { build() { Text('saved meanwhile') } }"


def _stand_ins(monkeypatch, m, project, files, program=reformat, during=lambda: None):
    """`files` in the project, and the stand-ins for the formatter program and the build (`during`: what happens
    on the computer while it builds). The project as it is now."""
    for rel, text in files.items():
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text(text, encoding="utf-8")
    compiler = Compiler(m.data / install.BUILD)

    def build(run, project):
        during()
        return compiler()

    monkeypatch.setattr(formatter, "_run", program)
    monkeypatch.setattr(finish, "build", build)
    return _tree(project)


def test_format_writes_only_the_proven_files_into_the_project(monkeypatch):
    """format writes only the files its build proved, keeps a rejected or freshly saved file as it is, and builds."""
    m = Cmd(monkeypatch, []).ms[0]
    top = finish.target(m)
    before = _stand_ins(monkeypatch, m, top, {HOME: CLEAN, ORDER: arrows(4), CART: CLEAN},
                        during=lambda: (top / CART).write_text(SAVED, encoding="utf-8"))
    assert format_command.run(["Cool"]) == 0
    after = _tree(top)
    assert {rel for rel in before | after if before.get(rel) != after.get(rel)} == {HOME, CART}
    assert (top / HOME).read_text(encoding="utf-8") == CLEAN.replace(" ", "\n") and not errors(top)
    assert (top / CART).read_text(encoding="utf-8") == SAVED
    assert not (m.data / install.BUILD).exists() and not (m.data / KEPT).exists()


@pytest.mark.parametrize("files, program, code, already", [
    pytest.param({HOME: CLEAN}, lambda app, *joins: {}, 1, False, id="the formatter can't run"),
    pytest.param({HOME: CLEAN}, no_reply, 1, False, id="the formatter fails partway"),
    pytest.param({ORDER: arrows(4)}, reformat, None, False, id="the only file to format is left as it was"),
    pytest.param({PLAIN: READABLE}, reformat, 0, True, id="nothing to format"),
])
def test_only_code_the_formatter_went_through_is_called_already_formatted(monkeypatch, capsys, files, program, code,
                                                                          already):
    """The project stays as it was in each case, and only the last one's is said to be formatted already: a
    formatter that couldn't run or failed partway (exit 1), or that left a file, knows no such thing."""
    m = Cmd(monkeypatch, []).ms[0]
    top = finish.target(m)
    before = _stand_ins(monkeypatch, m, top, files, program)
    assert code in (None, format_command.run(["Cool"])) and _tree(top) == before
    said = capsys.readouterr()
    assert (t("format.nothing", project=top) in said.out + said.err) is already


def test_a_project_that_doesnt_build_is_left_untouched(monkeypatch):
    m = Cmd(monkeypatch, []).ms[0]
    top = finish.target(m)
    before = _stand_ins(monkeypatch, m, top, {HOME: CLEAN, ORDER: "Column()\n=> {}\n"})  # the user's own broken edit
    assert format_command.run(["Cool"]) == 1 and _tree(top) == before


def test_a_stopped_migration_is_refused(monkeypatch):
    """Its final build formats it: until then the code is the AI's to work on."""
    Cmd(monkeypatch, [], names=())
    m = _stopped("Cool_20261024-170000")
    before = _stand_ins(monkeypatch, m, m.work / "migrated", {HOME: CLEAN})
    assert format_command.run(["Cool"]) == 1 and _tree(m.work / "migrated") == before


@pytest.mark.parametrize("args", [[], ["Cool", "Other"], ["--device"]])
def test_wrong_arguments_are_a_usage_error(args):
    assert format_command.run(args) == 2
