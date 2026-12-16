"""On Windows without MXC: a Medium Codex host and a mandatory, separate Low executor.

The shared Windows helper owns tokens, labels, desktops, filesystem enforcement and their undo; Codex still owns
tool selection and approvals. Its exec-server handles *both* processes and built-in file operations;
CODEX_EXEC_SERVER_URL excludes the host's local executor. The private transport carries no provider credentials.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from harmonify.ai.backend import CUSTOM_KEY_VAR
from harmonify.ai.codex import executor
from harmonify.system import box, files
from harmonify.system.box import launcher

POLICY = "low-executor.json"


def key(state: Path) -> str:
    return "codex:" + os.path.normcase(str(state.resolve()))


def prepare(program: Path, permissions: dict, root: Path, state: Path, table: dict[str, str],
            data: Path | None = None) -> Path:
    """Materialize one policy for the shared Low launcher; its runtime has no host auth, settings or state.

    Codex delegates enforcement to this Low box rather than starting another restricted-token sandbox on a desktop
    hardcoded to Winsta0. Host state remains Medium-readable and never Low-writable.
    """
    from harmonify.ai.codex import program_argv
    from harmonify.system.box import windows

    runtime = root / ".harmonify" / "executor"
    files.remove_tree(root, ".harmonify/executor")
    files.make_beneath(root, ".harmonify/executor")
    env = box.own_home(runtime, table)
    env |= {"CODEX_HOME": str(runtime / "codex"), "TMPDIR": str(root / ".harmonify/tmp")}
    Path(env["CODEX_HOME"]).mkdir()
    fs = permissions["filesystem"]
    hidden = tuple(Path(p) for p, access in fs.items() if access == "deny")
    fixed = tuple(Path(p) for p, access in fs.items() if access == "read" and not p.startswith(":"))
    writable = tuple(Path(p) for p, access in fs.items() if access == "write")
    policy = box.Policy(rw=writable, ro_inside_rw=fixed, hidden=(*hidden, state), env=env, cwd=root, data=data)
    state.mkdir(parents=True, exist_ok=True)
    path = state / POLICY
    record = windows.prepare(policy, {"codex-executor": [*program_argv(program), "exec-server", "--listen", "stdio"]},
                             key(state), service=False)
    files.replace_beneath(state, POLICY, launcher.dump(policy))
    files.replace_beneath(state, path.with_suffix(".windows.json").name, record)
    return path


def bridge(path: Path) -> executor.Bridge:
    from harmonify.system.box import windows

    policy = launcher.load(path.read_bytes())
    record = windows.ready(path)
    if record.get("engine") != windows.LOW:
        raise OSError("Codex's Low executor was not prepared")
    program = record.get("programs", {}).get("codex-executor")
    if not isinstance(program, list) or not program or not all(isinstance(s, str) for s in program):
        raise OSError("Codex's Low executor program is missing")
    # This launcher stays Medium and reads its protected policy. It starts only the server at Low, with the
    # policy's explicit environment, inherited pipes and a kill-on-close job; commands never receive bridge.url.
    argv = [sys.executable, "-I", "-X", "utf8", "-m", "harmonify.system.box.windows", "low", str(path), "--", *program]
    return executor.Bridge(argv, dict(os.environ), policy.cwd)


def launch(program: Path, state: Path) -> list[str]:
    from harmonify.ai.codex import launch as native_launch

    return [sys.executable, "-I", "-X", "utf8", "-m", __name__, str(state / POLICY), "--", *native_launch(program)]


def stop(state: Path) -> None:
    from harmonify.system.box import windows

    windows.end_services(key(state))


def main(argv: list[str]) -> int:
    try:
        if len(argv) < 3 or argv[1] != "--":
            raise ValueError("the executor needs its prepared policy and Codex host command")
        # a custom service's key is the Codex host's alone: out of this wrapper's own environment before it starts
        # anything, so the launcher of the Low server never inherits it, and given only to the Codex host below
        own = {name: os.environ.pop(name) for name in list(os.environ) if name.upper() == CUSTOM_KEY_VAR}
        with bridge(Path(argv[0])) as transport:
            return transport.supervise(argv[2:], dict(os.environ) | own)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        # Never print a private transport URL or any server output; the ordinary Codex host retains its own stderr.
        print(f"harmonify: Codex's sandbox couldn't start ({type(error).__name__}). Migration stopped.", file=sys.stderr)
        return launcher.REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
