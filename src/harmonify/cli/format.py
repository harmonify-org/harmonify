"""harmonify format NAME: formats the ArkTS of a finished migration's HarmonyOS project. A migration's final build
formats it already; this is for projects that were finished unformatted.

It works on install's build copy: the copy is built, formatted and built again (toolchain.formatter), and only the
files proven there are written to the project, each only while the project's own is still what was copied (an edit
made meanwhile stays). A project that doesn't build is left as it is."""

from __future__ import annotations

import time

from harmonify.cli import install
from harmonify.messages import t
from harmonify.migration import finish
from harmonify.migration.layout import Migration
from harmonify.system import files
from harmonify.terminal import blocks
from harmonify.toolchain import formatter


def run(args: list[str]) -> int:
    if len(args) != 1 or args[0].startswith("-") or not args[0].strip():
        blocks.say(t("format.usage"), err=True)
        return 2
    from harmonify import config
    from harmonify.cli.migrate import _no_box
    from harmonify.migration import index

    if (refused := _no_box()) is not None:  # its builds run in the sandbox: none, no build
        return refused
    with index.shared(f"format {args[0]}"):
        config.settled()  # a config change in progress lands before any setting is read
        try:
            return _format(args[0])
        except install.Refused as e:
            blocks.say(str(e), err=True)
            return 1


def _format(name: str) -> int:
    from harmonify import doctor
    from harmonify.cli import doctor as doctor_cli
    from harmonify.migration import layout

    v = install._entry(name, "format.pick")
    if isinstance(v, int):
        return v
    m, shown = Migration(v.entry.folder), install._name(v.entry)
    if v.state == "stopped":  # its final build formats it
        blocks.say(t("install.unfinished", name=shown), err=True)
        return 1
    if (project := install.project_of(m, shown, False)) is None:
        return 1
    if failures := doctor.install_failures(signing=False):  # it builds, and signs nothing
        doctor_cli.print_lines(failures)
        return 1
    with layout.take_run_lock(m, "format", wait=1):
        start = time.monotonic()
        try:
            with install.built(m, shown, project) as (result, copy):
                if not result.ok:
                    print()
                    install._build_failed(result, project, shown, False, "format.build_failed.next")
                    return 1
                print(t("install.built", time=install.seconds(start)))  # ends the "Building…" line
                print(t("format.formatting"), end=" ", flush=True)
                start = time.monotonic()
                done = formatter.checked(copy, result, lambda: install.build_copy(m, copy))
                print(t("install.built", time=install.seconds(start)))
                edited = 0
                for rel, was in done.files.items() if done.ran and done.result.ok else ():
                    new = files.read_beneath(copy, rel, formatter.LIMIT)
                    if new is not None and files.read_beneath(project, rel, formatter.LIMIT) == was:
                        files.replace_beneath(project, rel, new, 0o644)
                    else:
                        edited += 1
        except finish.FinishError as e:  # no result (the build lock busy, a time limit, no network): not the code
            print()
            blocks.say("\n".join([t("install.build_failed"), e.why]), err=True)
            return 1
    if not (done.ran and done.result.ok):
        blocks.say(t("format.failed", project=project), err=True)
        return 1
    n = len(done.files) - edited
    said = [t("format.done", n=n, project=project)] if n else []
    said += [t("format.edited", n=edited)] if edited else []
    said += [t("format.left", n=len(done.left))] if done.left else []
    blocks.say("\n".join(said or [t("format.nothing", project=project)]))
    return 0
