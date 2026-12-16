import subprocess
import sys

import pytest


def _hmfy(body: str) -> subprocess.Popen:
    code = f"import sys, harmonify.agent.hmfy.__main__ as m\nm.main = lambda a: {body}\nm.run()\n"
    return subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)


def test_a_reader_that_stops_early_leaves_a_successful_command_at_0():
    """`hmfy src-ui | Select-Object -First 5` closes the pipe after 5 lines; that's not a failure."""
    p = _hmfy("[print('row', i) for i in range(200000)]")
    p.stdout.readline()
    p.stdout.close()
    err = p.stderr.read().decode()
    assert p.wait() == 0 and "Error" not in err, err


def test_a_failed_command_whose_long_output_the_reader_cuts_short_still_fails():
    """`hmfy build` prints a failed build's text, then exits 1: a reader that stops early must not turn it into 0."""
    p = _hmfy("(print('BUILD FAILED\\n' + 'error line\\n' * 200000), sys.exit(1))")
    p.stdout.readline()
    p.stdout.close()
    err = p.stderr.read().decode()
    assert p.wait() == 1 and "Error" not in err, err


def test_output_left_for_the_flush_at_exit_goes_nowhere_once_the_reader_is_gone():
    """The last short line is written by Python's flush at exit, after the reader closed: the command's own code,
    not Python's 120."""
    p = _hmfy("(print('first', flush=True), sys.stdin.readline(), print('last'), sys.exit(4))")
    p.stdout.readline()
    p.stdout.close()
    p.stdin.write(b"go\n")
    p.stdin.close()
    err = p.stderr.read().decode()
    assert p.wait() == 4 and "Error" not in err, err


@pytest.mark.parametrize(("body", "code"), [("sys.exit(3)", 3), ("print('ok')", 0)])
def test_a_command_s_own_exit_code_is_kept(body, code):
    p = _hmfy(body)
    p.communicate()
    assert p.returncode == code


def test_an_invalid_argument_inside_a_command_is_still_its_failure():
    p = _hmfy("(_ for _ in ()).throw(OSError(22, 'Invalid argument'))")
    _, err = p.communicate()
    assert p.returncode == 1 and b"Invalid argument" in err


def test_a_forwarded_command_keeps_its_code_when_the_reader_stops_early():
    """Under a sandboxed AI tool a device command's output comes back through the mailbox: a reader that stops early
    still gets that command's own exit code."""
    body = ("(setattr(__import__('harmonify.agent.hmfy.harmonyos', fromlist=['x']), 'mailbox', "
            "lambda *a, **k: {'code': 3, 'out': 'row\\n' * 200000}), m.forward(['ui']))")
    p = _hmfy(body)
    p.stdout.readline()
    p.stdout.close()
    err = p.stderr.read().decode()
    assert p.wait() == 3 and "Error" not in err, err
