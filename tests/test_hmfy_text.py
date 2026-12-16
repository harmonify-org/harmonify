import re

import pytest

from harmonify.agent.hmfy import android, harmonyos, shell_text

OPERAND = re.compile(r"printf '([^']*)'")


def decode(line: str) -> list[str]:
    """Every printf operand on the line, rebuilt from its octal escapes, without the x sentinel."""
    out = []
    for octal in OPERAND.findall(line):
        assert re.fullmatch(r"(\\[0-7]{3})*x", octal), octal
        out.append(bytes(int(o, 8) for o in re.findall(r"\\([0-7]{3})", octal)).decode("utf-8"))
    return out


def strip(line: str) -> str:
    return OPERAND.sub("printf ''", line)


HOSTILE = ["'; rm -rf / #", "$(id)", "`id`", 'say "hi"', "a\nb\n", "100%", "ünï 中", "trail "]


@pytest.mark.parametrize("text", HOSTILE)
def test_harmonyos_type_line_holds_no_ai_bytes(text):
    lines = harmonyos.type_lines("455", "198", text)
    assert len(lines) == 1 and 'inputText 455 198 "$t"' in lines[0]
    assert "".join(decode(lines[0])) == text
    for word in ("rm -rf", "$(id)", "`id`", '"hi"', "中"):
        assert word not in strip(lines[0])


def test_long_text_is_sent_in_budgeted_calls():
    text = ("é" * 2500 + "\n") * 4  # about 20 KB
    lines = harmonyos.type_lines("1", "2", text)
    assert "inputText 1 2" in lines[0] and all('uiInput text "$t"' in line for line in lines[1:])
    assert all(len("".join(decode(line)).encode()) <= shell_text.BUDGET for line in lines)
    assert "".join("".join(decode(line)) for line in lines) == text
    assert all(len(line) < 32_000 for line in lines)  # Windows' command line


def test_android_type_lines_per_line_with_enter_between():
    lines = android.src_type_lines("a b\n\nc")
    joined = "; ".join(lines)
    assert [d for line in lines for d in decode(line)] == ["a%sb", "c"]  # no command for the empty line
    assert joined.count("input keyevent 66") == 2 and joined.count("input text") == 2
    assert len(lines) == 2  # one adb shell call per chunk, the Enters before the next one


def test_android_long_line_never_cuts_a_space_in_two():
    line = "a" * 5999 + " b"
    pieces = [d for x in android.src_type_lines(line) for d in decode(x)]
    assert len(pieces) > 1 and all(len(p) <= shell_text.BUDGET for p in pieces)
    assert "".join(pieces).replace("%s", " ") == line
    assert not any(p.endswith("%") for p in pieces)


@pytest.mark.parametrize("bad", ["ünï", "100%s", "tab\there"])
def test_android_type_refuses_before_any_device_call(bad, monkeypatch):
    monkeypatch.setattr(android, "adb", lambda *a, **k: pytest.fail("no device call"))
    with pytest.raises(SystemExit, match="refused"):
        android.src_type_text(bad)


def test_android_many_empty_lines_stay_in_budgeted_lines():
    lines = android.src_type_lines("a" + "\n" * 1800 + "b")
    assert all(len(line) < 32_000 for line in lines)
    assert "; ".join(lines).count("input keyevent 66") == 1800
    assert [d for line in lines for d in decode(line)] == ["a", "b"]


def test_text_that_is_not_utf8_is_refused_before_any_phone_call(monkeypatch):
    monkeypatch.setattr(harmonyos, "hdc", lambda *a, **k: pytest.fail("no device call"))
    with pytest.raises(SystemExit, match="refused: the text is not valid UTF-8"):
        harmonyos.type_text("10", "10", "a\udcff")
