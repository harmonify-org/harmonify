"""The `harmonify` command: dispatch, help, --version and the top-level error handling. Exit codes: 0 ok, 1 failed,
2 usage error, 130 Ctrl+C."""

from __future__ import annotations

import contextlib
import importlib
import io
import os
import sys
import tempfile
import traceback

from harmonify import channel
from harmonify.config import ConfigError
from harmonify.masking import Stream
from harmonify.messages import has, t
from harmonify.system import host
from harmonify.terminal import NotATerminal, error_text, vt_output

# command word -> module exposing run(args: list[str]) -> int; imported only when used, so a broken command module
# can't break --version or help. Only commands that exist are listed.
COMMANDS: dict[str, str] = {"setup": "harmonify.cli.setup", "migrate": "harmonify.cli.migrate",
                            "chat": "harmonify.cli.chat", "list": "harmonify.cli.list",
                            "status": "harmonify.cli.status", "remove": "harmonify.cli.remove", "cache": "harmonify.cli.cache",
                            "install": "harmonify.cli.install", "format": "harmonify.cli.format",
                            "config": "harmonify.cli.config",
                            "doctor": "harmonify.cli.doctor", "update": "harmonify.cli.update",
                            "uninstall": "harmonify.cli.uninstall"}
BUILT_IN = {"help": "help", "--version": "version"}  # word -> its help key


def _help_key(word: str) -> str:
    return BUILT_IN.get(word, word)


def _summary() -> str:
    words = [*BUILT_IN, *COMMANDS]
    width = max(map(len, words))
    lines = [f"  {w.ljust(width)}  {t(f'help.{_help_key(w)}.summary')}" for w in words]
    return "\n".join([t("cli.usage"), "", t("cli.commands"), *lines, "", t("cli.more"), "", f"harmonify {channel.label()}"])


def _unknown(word: str) -> int:
    print(t("cli.unknown", name=word), _summary(), sep="\n\n", file=sys.stderr)
    return 2


def _help(args: list[str]) -> int:
    if not args:
        print(_summary())
        return 0
    if len(args) > 1 or (args[0] not in BUILT_IN and args[0] not in COMMANDS):
        return _unknown(" ".join(args))
    key = _help_key(args[0])
    if key == "config":  # every setting with what it takes: made from the settings, so it never falls behind
        from harmonify.cli import config
        from harmonify.terminal import blocks

        blocks.say(config.help_text())
        return 0
    print(t(f"help.{key}.details") if has(f"help.{key}.details") else t(f"help.{key}.summary"))
    return 0


def _bare() -> int:
    """Bare `harmonify`: the setup line while a required step is unfinished (markers only: instant), the unfinished
    migrations, if any, then the commands summary."""
    from harmonify import setup
    from harmonify.cli import migrations  # only here: help and the other commands never load the index

    try:
        if not setup.complete(live=False):
            print(t("setup.not_finished", n=setup.position(setup.first_unfinished(False))), end="\n\n")
    except ConfigError:  # a broken config.json never stops bare harmonify: the summary still prints
        pass
    if block := migrations.unfinished():
        print("\n".join(block), end="\n\n")
    print(_summary())
    return 0


def _dispatch(args: list[str]) -> int:
    if not args:
        return _bare()
    word, rest = args[0], args[1:]
    if word in ("help", "-h", "--help"):
        return _help(rest)
    if word == "--version" and not rest:
        print(f"harmonify {channel.label()}")
        return 0
    if word in COMMANDS:
        if "--help" in rest or "-h" in rest:  # `harmonify migrate --help`: that command's help, never run
            return _help([word])
        return importlib.import_module(COMMANDS[word]).run(rest)
    return _unknown(" ".join(args))


def main(argv: list[str] | None = None) -> int:
    host.absolute_path()  # covers every bare-name run and every child's PATH
    for stream in (sys.stdout, sys.stderr):  # an ASCII or Latin-1 terminal prints '?' for Chinese, never crashes
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")
    plain = sys.stdout, sys.stderr
    # every print, error and traceback through the active mask (empty outside a migration: unchanged)
    sys.stdout, sys.stderr = (s if s is None or isinstance(s, Stream) else Stream(s) for s in plain)
    try:
        with vt_output():  # Windows: the console shows the colours and screens; its old mode back at exit
            return _main(argv)
    except SystemExit as e:  # sys.exit("text"): Python would print the text after the plain streams are back
        if e.code is None or isinstance(e.code, int):
            raise
        print(e.code, file=sys.stderr)
        return 1
    except BaseException:  # an uncaught error: its traceback through the mask, then exit 1 as Python would
        traceback.print_exc()
        return 1
    finally:
        sys.stdout, sys.stderr = plain


def _helper_result() -> None:
    """The Windows update or uninstall helper's result, said once at the next start; never stops harmonify."""
    try:
        from harmonify import update

        update.report_helper()
    except Exception:  # noqa: BLE001 - a damaged record or program folder must never break a command
        pass


def _temp_folder() -> None:
    """Windows: harmonify's own temp files and every child's (env.allowed) go to %ProgramData%\\Harmonify\\tmp,
    since Java and the build tools can't use a temp folder under some home folders. A root that can't be used leaves
    the user's: the command that needs it says why."""
    from harmonify import config
    from harmonify.system import env

    try:  # the lookup too: help, --version and uninstall still run when ProgramData can't be found
        if (root := config.windows_root()) is None:
            return
        tmp = str(config.private_dir(root / "tmp", own=True))
    except ConfigError:
        return
    env.TEMP = tempfile.tempdir = tmp


EBADARCH = 86  # macOS: "Bad CPU type in executable"

def _main(argv: list[str] | None) -> int:
    try:
        _helper_result()
        args = sys.argv[1:] if argv is None else argv
        if args[:1] != ["uninstall"]:  # uninstall reads the root, never makes it (nor its temp folder) to delete it
            _temp_folder()
        code = _dispatch(args)
        if sys.stdout:  # None when started with stdout closed
            try:
                sys.stdout.flush()  # here, not at exit: no traceback and no exit 120 when the output can't be written
            except OSError:  # a reader that went away (| head), a full disk (> /dev/full)
                os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
                return 1
        return code
    except BrokenPipeError:  # `harmonify list | head -2`: the reader has what it wanted; no traceback, no exit 120
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except ConfigError as e:
        text = error_text(e)
        print(text if text.startswith("harmonify ") else f"harmonify: {text}", file=sys.stderr)
        return 1
    except PermissionError as e:  # macOS's privacy setting for a protected folder or volume: say where to allow it
        if not (folder := host.privacy_folder(e.filename, e)):
            raise
        print(f"harmonify: {t('privacy.folder.macos', path=e.filename, folder=folder)}", file=sys.stderr)
        return 1
    except OSError as e:  # macOS: a tool built for Intel Macs only (EBADARCH); no Rosetta
        if sys.platform != "darwin" or e.errno != EBADARCH:
            raise
        print(f"harmonify: {t('intel_only.macos', tool=os.path.basename(e.filename or '?'))}", file=sys.stderr)
        return 1
    except NotATerminal as e:  # its text names the valid choices, if any
        print(e, file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):  # EOFError: the terminal went away during a question
        with contextlib.suppress(OSError):  # ...and with it stderr
            print(t("cli.stopped"), file=sys.stderr)
        drop_dead_streams()
        return 130


def drop_dead_streams() -> None:
    """Flushes stdout and stderr; one that can't be written (a closed window) goes to /dev/null, so what's left for it
    goes nowhere instead of making the exit code 120."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except OSError:
            os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())
