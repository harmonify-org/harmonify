"""What Claude Code runs for every Bash command (CLAUDE_CODE_SHELL_PREFIX: "$1 contains the full shell invocation"):
the invocation runs in the shell Claude Code chose, inside a box of the round's policy (HARMONIFY_BOX_POLICY).
Nothing runs outside the box: no policy, no command."""

from __future__ import annotations

import dataclasses
import json
import os
import shlex
import signal
import sys
from pathlib import Path

from harmonify.system import box

VAR = "HARMONIFY_BOX_POLICY"
REFUSED = 126  # the shell's "can't run"


def dump(policy: box.Policy) -> bytes:
    paths = {k: [str(p) for p in getattr(policy, k)] for k in ("ro", "rw", "ro_inside_rw", "hidden")}
    return json.dumps(paths | {"data": None if policy.data is None else str(policy.data), "net": policy.net,
                               "hosts": list(policy.hosts), "env": policy.env, "cwd": str(policy.cwd)}, indent=1).encode()


def load(data: bytes) -> box.Policy:
    """The policy `dump` wrote; ValueError for anything else."""
    obj = json.loads(data)
    if not isinstance(obj, dict) or obj.get("net") not in ("none", "fetch"):
        raise ValueError("not a box policy")
    paths = {k: tuple(Path(p) for p in obj[k]) for k in ("ro", "rw", "ro_inside_rw", "hidden")}
    env = obj["env"]
    if not all(isinstance(p, str) and os.path.isabs(p) for k in paths for p in obj[k]) or not isinstance(env, dict) \
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()) \
            or (obj.get("data") is not None and not (isinstance(obj["data"], str) and os.path.isabs(obj["data"]))):
        raise ValueError("not a box policy")
    return box.Policy(**paths, net=obj["net"], hosts=tuple(map(str, obj["hosts"])), env=env, cwd=Path(obj["cwd"]),
                      data=Path(obj["data"]) if obj.get("data") is not None else None)


def script(folder: Path, policy: box.Policy, name: str = "box-launch") -> Path:
    """A shell script with the round's whole box written in, so a command costs a shell and the sandbox's start, no
    Python. Claude Code runs it with $SHELL set to the shell it chose. Linux runs the Python launcher instead, since
    its box is checked after bwrap binds its folders, which a shell line can't do. A command box never reaches a
    network or loopback."""
    from harmonify import config
    from harmonify.system import files

    if policy.net != "none" or policy.loopback:
        raise ValueError("a command box reaches no network")
    config.private_dir(folder, own=True)
    policy = box.made(policy)
    if sys.platform == "win32":
        python = sys.executable.replace("'", "'\\''")
        text = f"#!/bin/sh\nexec '{python}' -I -m harmonify.system.box.launcher \"$@\"\n"
    elif sys.platform != "darwin":  # the box written beside the script and named in it, as a shell line holds it
        files.replace_beneath(folder.parent, Path(folder.name) / (name + ".json"), dump(policy), 0o600)
        pinned = {VAR: str(folder / (name + ".json"))}
        if config_dir := os.environ.get("HARMONIFY_CONFIG_DIR"):  # the settings the round was made with
            pinned["HARMONIFY_CONFIG_DIR"] = config_dir
        text = ("#!/bin/sh\nexec /usr/bin/env " + " ".join(shlex.quote(f"{k}={v}") for k, v in pinned.items()) +
                f" {shlex.quote(sys.executable)} -I -m harmonify.system.box.launcher \"$@\"\n")
    else:
        names = dict.fromkeys(q for p in (*policy.ro, *policy.rw) for q in (os.path.abspath(p), os.path.realpath(p)))
        shown = "|".join(f"{shlex.quote(q)}|{shlex.quote(q.rstrip('/'))}/*" for q in names) or "''"
        # macOS's /bin/sh is a stand-in that starts bash: dash saves 2.6 ms of the launcher's 11.6 ms there (measured)
        sh = "/bin/dash" if os.access("/bin/dash", os.X_OK) else "/bin/sh"
        text = (f"#!{sh}\n# harmonify's sandbox launcher for this round's commands, written by harmonify\n"
                f'[ $# -eq 1 ] || {{ echo "harmonify: refused: the sandbox launcher takes one shell invocation" >&2; '
                f"exit {REFUSED}; }}\n"
                "cd -P . 2>/dev/null && here=$PWD || here=\n"
                f"case $here in {shown}) ;; *) here={shlex.quote(str(policy.cwd))} ;; esac\n"
                'shell=/bin/bash; case ${SHELL##*/} in zsh|bash) case $SHELL in /*) [ -x "$SHELL" ] && shell=$SHELL ;; '
                "esac ;; esac\n"
                f"{box._os().launch_line(policy, folder / (name + '.sb'))}\n")
    files.replace_beneath(folder.parent, Path(folder.name) / name, text.encode(), 0o700)
    return folder / name


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("harmonify: refused: the sandbox launcher takes one shell invocation", file=sys.stderr)
        return REFUSED
    try:
        policy = load(Path(os.environ[VAR]).read_bytes())
    except (KeyError, OSError, ValueError, TypeError) as e:
        print(f"harmonify: refused: this round's sandbox settings can't be read ({type(e).__name__})", file=sys.stderr)
        return REFUSED
    try:  # Claude Code starts each command in the agent's current folder (`cd migrated` stays): kept when visible
        here = Path(os.getcwd())
        shown = {Path(q) for p in (*policy.ro, *policy.rw) for q in (os.path.abspath(p), os.path.realpath(p))}
        if any(here == p or p in here.parents for p in shown):
            policy = dataclasses.replace(policy, cwd=here)
    except OSError:
        pass
    if sys.platform == "win32":  # Windows never sets this prefix: its commands go through claude_windows' own
        print("harmonify: refused: on Windows, commands run through harmonify's own prefix (claude_windows)",
              file=sys.stderr)
        return REFUSED
    # the shell Claude Code chose, as the script's line: $SHELL when zsh or bash, else /bin/bash
    shell = os.environ.get("SHELL", "")
    if os.path.basename(shell) not in ("zsh", "bash") or not os.path.isabs(shell) or not os.access(shell, os.X_OK):
        shell = "/bin/bash"
    command = [*box.command_shell(policy), shell, argv[0]]
    try:
        p = box.popen(policy, command)
    except (OSError, NotImplementedError) as e:
        print(f"harmonify: refused: the sandbox couldn't start: {e}", file=sys.stderr)
        return REFUSED
    for sig in (signal.SIGTERM, signal.SIGINT, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])):
        signal.signal(sig, lambda n, _: p.send_signal(n))
    code = p.wait()
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
