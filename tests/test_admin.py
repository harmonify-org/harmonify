import pytest

from harmonify import terminal
from harmonify.messages import t
from harmonify.system import admin

SCRIPT = 'umask 022; printf "%s" "$1" > /dev/null'  # a caller's constant script; values come after it
FAKE = """#!/bin/sh
printf '%s\\0' "$@" > "$ARGV_FILE"
[ -n "$PKEXEC_SAY" ] && echo "$PKEXEC_SAY" >&2
exit "$PKEXEC_EXIT"
"""


@pytest.mark.posix  # pkexec; Windows asks through UAC, which no test may raise (conftest)
def test_results_and_no_injection(tmp_path, monkeypatch, capsys):
    """pkexec's exits map to ok or refused, else the sudo command is printed; each value stays its own argv item."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "pkexec").write_text(FAKE)
    (bin_ / "pkexec").chmod(0o755)
    record = tmp_path / "argv"
    monkeypatch.setenv("ARGV_FILE", str(record))
    monkeypatch.setenv("PATH", str(bin_))  # only the fake: never the system's pkexec
    monkeypatch.setattr(terminal, "text", lambda prompt, **k: "")  # the Enter after a printed command
    values = ["a b; rm -rf ~", "$(id)", "it's\nnew", "--user"]
    argv = ["/bin/sh", "-c", SCRIPT, "sh", *values]
    for code, say, state in ((0, "", "ok"), (126, "", "refused"), (127, "", "refused"),
                             (127, "Error executing command as another user: No authentication agent found.",
                              "unavailable")):
        monkeypatch.setenv("PKEXEC_EXIT", str(code))
        monkeypatch.setenv("PKEXEC_SAY", say)
        assert admin.run_admin(argv, "why").state == state
        assert record.read_bytes().split(b"\0")[:-1] == [a.encode() for a in argv]
    record.unlink()
    capsys.readouterr()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    r = admin.run_admin(argv, "Lets phones be used over USB.")
    out = capsys.readouterr().out
    assert r.state == "unavailable" and not record.exists()
    assert r.command.startswith("sudo /bin/sh -c ") and r.command in out
    assert out.index("Lets phones be used over USB.") < out.index(t("admin.manual")) < out.index(r.command)
