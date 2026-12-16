"""harmonify update: the installer in repair mode. Works before setup; refused while a migration runs or
waits. Linux runs the checked new installer script at once, holding the shared lock for it (--lock-held); Windows
starts it as a helper that finishes after harmonify exits, and the next start says how it went."""

from __future__ import annotations

import contextlib
import subprocess
import sys

from harmonify import channel, config, update
from harmonify.cli.setup import refuse_elevated
from harmonify.messages import t
from harmonify.migration import index
from harmonify.system import files


def run(args: list[str]) -> int:
    if args:
        from harmonify.cli import _unknown

        return _unknown(" ".join(["update", *args]))
    if refuse_elevated():
        return 1
    p = update.program()
    if p is None:
        print(t("update.not_installer"), file=sys.stderr)
        return 1
    if update.bundle(p):  # a zip install's saved installer names no reachable host: never fetch or run it
        print(t("update.bundle", line=update.repair_line()), file=sys.stderr)
        return 1
    hosts = update.source(p)
    old = update.installed()

    def failed(reason: object) -> int:
        print(t("update.failed", reason=reason, version=channel.label(old), line=update.repair_line()), file=sys.stderr)
        return 1

    # before setup there is no settings folder, and nothing that could run: none is made for the lock
    with index.shared("harmonify update") if config.config_path().is_dir() else contextlib.nullcontext():
        if (running := index.running()) is not None:  # a migration holding only its own run lock
            raise config.ConfigError.keyed("lock.migration_running", name=running.name)
        try:
            data = update.manifest(update.MAIN_HOST)
            new = str(data["version"])
            if channel.order(new) <= channel.order(old):
                print(t("update.newest", version=channel.label(old)))
                return 0
            was, now = channel.label(old), channel.label(new)
            if was == now:  # a second build of one version: only the versions themselves tell them apart
                was, now = old, new
            print(t("update.available", old=was, new=now), flush=True)
            body = update.script(data, hosts["files"])
        except (OSError, ValueError) as e:
            return failed(e)
        path = p / f".update-{update.SCRIPT}"
        files.atomic_write(path, body, mode=0o600, prefix=".update-tmp-")
        if sys.platform == "win32":  # pragma: no cover - the VM check runs it
            update.write_helper(p, "update")
            try:
                update.start_helper(*update.helper_command(path, update.our_pids(), p, update.proxy()))
            except OSError as e:
                return failed(e)
            print(t("update.after_exit"))
            return 0
        # Linux replaces a running program's files safely: the script swaps them now, under this process's lock
        stopped = False
        try:
            script = subprocess.Popen(["sh", str(path), "--lock-held"], env=update.script_env(), stdin=subprocess.DEVNULL)
            while True:
                try:
                    code = script.wait()
                    break
                except KeyboardInterrupt:  # Ctrl+C reached the script too: it puts the old version back, then exits
                    stopped = True
        finally:
            path.unlink(missing_ok=True)
        if code:  # a stop after the new version was in place finishes, and exits 0: updated
            failed(t("cli.stopped").rstrip(".。") if stopped else f"the installer stopped (exit {code})")
            return 130 if stopped else 1
        print(t("update.done", version=now))
        return 0
