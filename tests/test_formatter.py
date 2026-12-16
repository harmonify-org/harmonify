"""formatter.checked: a project that builds is formatted and proven with a build, and what that build
rejects is taken back. The formatter program needs the HarmonyOS tools, so `reformat` stands in for it and `Compiler`
for the build; both work on the files on disk, as the real ones do."""

import os

import pytest

from harmonify.migration import finish
from harmonify.toolchain import formatter, hvigor

PAGES = "entry/src/main/ets/pages"
HOME, ORDER, PLAIN = f"{PAGES}/Home.ets", f"{PAGES}/Order.ets", f"{PAGES}/Plain.ets"
KEPT = ".harmonify/unformatted"
CLEAN = "struct Home { build() { Text('hi') } }"  # the AI's whole component on one line
READABLE = "struct Plain {\n}\n"  # nothing to format
UNSAFE = "struct Odd { build() { Text(`two  blanks`) } }"  # the stand-in formatter refuses a template string


def arrows(n):
    """One line with `n` arrow functions: formatted, each `=>` starts a line, which the stand-in compiler rejects."""
    return "Column() { " + " ".join(f"Button('b{i}').onClick(() => {{ go({i}) }})" for i in range(n)) + " }"


def code(app):
    return {p.relative_to(app).as_posix(): p.read_text(encoding="utf-8") for p in sorted(app.rglob("*.ets"))}


def reformat(app, *joins):
    """formatter.js's stand-in. A one-line file gets a line break at every space, its original saved beside the app
    first (one with a template string is left, and said so); with `<file>:<line>` joins, each named line goes back
    onto the line before."""
    if not joins:
        done, left = [], []
        for rel, text in code(app).items():
            if "`" in text:
                left.append([rel, "formatting would change the code"])
            elif " " in text and "\n" not in text:
                saved = app.parent / KEPT / rel
                saved.parent.mkdir(parents=True, exist_ok=True)
                saved.write_text(text, encoding="utf-8")
                (app / rel).write_text(text.replace(" ", "\n"), encoding="utf-8")
                done.append(rel)
        return {"formatted": done, "left": left}
    named, joined = {}, []
    for rel, line in (j.rsplit(":", 1) for j in joins):
        named.setdefault(rel, set()).add(int(line))
    for rel, lines in named.items():
        rows = (app / rel).read_text(encoding="utf-8").split("\n")
        for n in sorted((n for n in lines if 1 < n <= len(rows)), reverse=True):
            rows[n - 2:n] = [f"{rows[n - 2]} {rows[n - 1]}"]
            joined.append(rel)
        (app / rel).write_text("\n".join(rows), encoding="utf-8")
    return {"joined": sorted(set(joined))}


def errors(app, blame=None, windows=False):
    """What the stand-in compiler says of the files in `app` now: no line may start with `=>` (a rule the formatter
    can't know), the first such line of each file reported as hvigor does. `blame`: the file an error names in place
    of its own; `windows`: the path spelled with backslashes."""
    out = []
    for rel, text in code(app).items():
        bad = [n for n, line in enumerate(text.split("\n"), 1) if line.startswith("=>")]
        if bad:
            path = f"{app.as_posix()}/{(blame or {}).get(rel, rel)}"
            out.append("ERROR: 10505001 ArkTS Compiler Error Error Message: Expression expected. At File: "
                       f"{path.replace('/', chr(92)) if windows else path}:{bad[0]}:1")
    return out


class Compiler:
    """The build's stand-in: it passes when `errors` finds nothing, and remembers the code each build saw."""

    def __init__(self, app, **how):
        self.app, self.how, self.seen = app, how, []

    def __call__(self):
        self.seen.append(code(self.app))
        if found := errors(self.app, **self.how):
            return hvigor.Result(False, errors=found)
        hap = self.app / "entry/build/default/outputs/default/entry-default-unsigned.hap"
        hap.parent.mkdir(parents=True, exist_ok=True)
        hap.write_bytes(b"hap")
        return hvigor.Result(True, hap=hap)


def project(tmp_path, monkeypatch, files):
    app = tmp_path / "work/migrated"
    for rel, text in files.items():
        (app / rel).parent.mkdir(parents=True, exist_ok=True)
        (app / rel).write_text(text, encoding="utf-8")
    monkeypatch.setattr(formatter, "_run", reformat)
    return app


def no_reply(app, *joins):
    """The formatter program stopped or failed after its work: the files rewritten, nothing said."""
    said = reformat(app, *joins)
    return said if joins else {}


def unwritten(app, *joins):
    """The formatter program saved Order.ets as it was, then couldn't write it formatted: left, it says."""
    said = reformat(app, *joins)
    if not joins:
        (app / ORDER).write_bytes((app.parent / KEPT / ORDER).read_bytes())
        said = {"formatted": [rel for rel in said["formatted"] if rel != ORDER],
                "left": [[ORDER, "EACCES: permission denied"]]}
    return said


@pytest.mark.parametrize("order, how, formatted", [
    pytest.param(CLEAN, {}, {HOME, ORDER}, id="formatted code that builds stays formatted"),
    pytest.param(arrows(3), {}, {HOME, ORDER}, id="three rejected line breaks are taken back in the three tries"),
    pytest.param(arrows(3), {"windows": True}, {HOME, ORDER}, id="the same with Windows' paths in the errors"),
    pytest.param(arrows(4), {}, {HOME}, id="a file still rejected after three tries goes back, the other stays"),
    pytest.param(arrows(1), {"blame": {ORDER: HOME}}, set(), id="no build without the named file: all go back"),
    pytest.param(arrows(1), {"blame": {ORDER: PLAIN}}, set(), id="errors naming no formatted file: all go back"),
    pytest.param(UNSAFE, {}, {HOME}, id="a file the formatter refuses is left"),
    pytest.param(arrows(4), {"program": no_reply}, {HOME}, id="a formatter that says nothing: its files proven too"),
    pytest.param(CLEAN, {"program": unwritten}, {HOME}, id="a file saved but not written is left, not formatted"),
])
def test_a_formatted_project_always_builds(tmp_path, monkeypatch, order, how, formatted):
    """Whatever the build of the formatted code says, the project builds at the end and differs by line breaks only."""
    before = {HOME: CLEAN, ORDER: order, PLAIN: READABLE}
    app = project(tmp_path, monkeypatch, before)
    how = dict(how)
    program = how.pop("program", reformat)
    monkeypatch.setattr(formatter, "_run", program)
    compiler = Compiler(app, **how)
    done = formatter.checked(app, hvigor.Result(True), compiler)
    now = code(app)
    assert done.result.ok and not errors(app, **how)
    assert done.files == {rel: before[rel].encode() for rel in formatted}  # each with what it was before
    if program is not no_reply:  # the files it tried and that stay as they were
        assert done.ran and set(done.left) == {HOME, ORDER} - formatted
    assert {rel for rel in now if now[rel] != before[rel]} == formatted
    assert all(now[rel].split() == before[rel].split() for rel in now)  # the same code: only line breaks differ
    if HOME in formatted:  # no error named it: none of its line breaks is taken back
        assert now[HOME] == CLEAN.replace(" ", "\n")
    assert not (app.parent / KEPT).exists()
    # each build takes minutes: the formatted code, three tries, one without the rejected files, one without any
    assert len(compiler.seen) <= 6


def test_code_with_nothing_to_format_is_not_built_again(tmp_path, monkeypatch):
    """Code with nothing to format is not built again."""
    app = project(tmp_path, monkeypatch, {PLAIN: READABLE})
    built = hvigor.Result(True)
    assert formatter.checked(app, built, lambda: pytest.fail("built again")) == formatter.Formatted(built, True)
    assert code(app) == {PLAIN: READABLE} and not (app.parent / KEPT).exists()


@pytest.mark.parametrize("error, at", [
    pytest.param(KeyboardInterrupt(), -1, id="stopped while the formatter saved a file as it was"),
    pytest.param(KeyboardInterrupt(), 0, id="stopped while the formatter worked"),
    pytest.param(KeyboardInterrupt(), 1, id="stopped during the first build"),
    pytest.param(finish.FinishError("migrated", "the build lock stayed busy"), 2, id="no build result mid-repair"),
])
def test_a_stop_or_a_build_that_cant_run_puts_every_file_back(tmp_path, monkeypatch, error, at):
    """A stop or a build that can't run raises, and the project is the AI's code again with nothing left beside it."""
    before = {HOME: CLEAN, ORDER: arrows(2), PLAIN: READABLE}
    app = project(tmp_path, monkeypatch, before)
    compiler = Compiler(app)

    def stopped(app, *joins):
        if at:  # half of the first save written, under its temporary name; the file itself not touched yet
            half = app.parent / KEPT / f"{HOME}.formatting"
            half.parent.mkdir(parents=True)
            half.write_text(CLEAN[:9], encoding="utf-8")
        else:  # after rewriting the files, before it could say which
            reformat(app, *joins)
        raise error

    if at < 1:
        monkeypatch.setattr(formatter, "_run", stopped)

    def build():
        if len(compiler.seen) == at - 1:
            raise error
        return compiler()

    with pytest.raises(type(error)):
        formatter.checked(app, hvigor.Result(True), build)
    assert code(app) == before and not (app.parent / KEPT).exists()
    assert {p.relative_to(app).as_posix() for p in app.rglob("*") if p.is_file()} == set(before)  # nor a new file


TOOLS_PLACE = "sdk/default/openharmony/ets/build-tools/ets-loader"  # the Command Line Tools'
OTHER_PLACE = "sdk/HarmonyOS-6.1/openharmony/ets/build-tools/ets-loader"  # sorts before `default`
NAMESAKE = "sdk/default/hms/ets/build-tools/ets-loader"  # the real SDK has it, and it sorts before the parser's
ARKTS, PLAIN_TS = '{"compilerOptions": {"ets": {"render": {}}}}', '{"compilerOptions": {"target": "ES2021"}}'
OUTSIDE = {"sdk/default": "a link"}  # to an SDK with a parser, outside these tools' SDK folder


@pytest.mark.parametrize("folders, found", [
    pytest.param({TOOLS_PLACE: ARKTS}, TOOLS_PLACE, id="the Command Line Tools' place"),
    pytest.param({OTHER_PLACE: ARKTS}, OTHER_PLACE, id="another place under sdk"),
    pytest.param({OTHER_PLACE: ARKTS, TOOLS_PLACE: ARKTS}, TOOLS_PLACE, id="of several SDKs, the one it builds with"),
    pytest.param({NAMESAKE: None, TOOLS_PLACE: ARKTS}, TOOLS_PLACE, id="past a folder that only has the name"),
    pytest.param({TOOLS_PLACE: PLAIN_TS}, None, id="a tsconfig without the ArkTS settings"),
    pytest.param({NAMESAKE: None}, None, id="only a folder that has the name"),
    pytest.param({}, None, id="no SDK"),
    pytest.param(OUTSIDE, None, marks=pytest.mark.symlinks, id="never one a link leads to outside the SDK"),
    pytest.param(OUTSIDE | {OTHER_PLACE: ARKTS}, OTHER_PLACE, marks=pytest.mark.symlinks,
                 id="past a link leading outside the SDK"),
])
def test_the_arkts_parser_is_found_by_what_its_folder_holds(tmp_path, folders, found):
    """The ArkTS parser is found by what its folder holds. `folders`: each ets-loader's tsconfig.json text, or None."""
    tools = tmp_path / "tools"

    def parser(folder, tsconfig):
        folder.mkdir(parents=True)
        if tsconfig:
            (folder / "tsconfig.json").write_text(tsconfig, encoding="utf-8")
            (folder / "node_modules/typescript/lib").mkdir(parents=True)
            (folder / "node_modules/typescript/lib/typescript.js").write_text("", encoding="utf-8")

    for rel, tsconfig in folders.items():
        if rel in OUTSIDE:
            parser(tmp_path / "elsewhere" / os.path.relpath(TOOLS_PLACE, rel), ARKTS)
            (tools / rel).parent.mkdir(parents=True, exist_ok=True)
            os.symlink(tmp_path / "elsewhere", tools / rel, target_is_directory=True)
        else:
            parser(tools / rel, tsconfig)
    assert formatter.loader(tools) == (tools / found if found else None)
