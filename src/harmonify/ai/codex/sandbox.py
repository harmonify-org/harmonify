"""Per-round native Codex permissions and an independently judged containment check. No model request or login."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from harmonify import config
from harmonify.messages import Key
from harmonify.system import env as system_env
from harmonify.system import box, files, host

if TYPE_CHECKING:
    from harmonify.ai.backend import Kind
    from harmonify.migration.layout import Migration

APPROVAL_POLICY = "never"  # No escalation or automatic review outside the sandbox.
CHECK_TIMEOUT = 30


def low_mode() -> bool:
    """Use the shared Low box only on Windows without a working process container."""
    if sys.platform != "win32":
        return False
    from harmonify.system.box import mxc

    return not mxc.available()[0]


def failure(detail: str) -> config.ConfigError:
    from harmonify import masking

    return config.ConfigError.keyed("ai.codex_sandbox_failed", what=detail if isinstance(detail, Key)
                                    else masking.active().text(detail)[:400])


def _resolved(path: Path) -> str:
    """Follow runtime links, but never turn a linked migration root into an outside grant."""
    return str(path.resolve())


def no_links(m: Migration, path: Path) -> None:
    current = m.folder
    for part in ("", *path.relative_to(m.folder).parts):
        current = current / part
        if files.is_link(current):
            raise failure(f"permission path is a link: {current}; restore the migration folder and try again")


def python() -> str:
    return sys.executable


def tool(kind: Kind) -> Path:
    return system_env.tools_dir() / (system_env.TOOLS[kind] + (".exe" if sys.platform == "win32" else ""))


def profile(m: Migration | None, kind: Kind, program: Path, root: Path, check: bool = False) -> dict:
    """Codex's built-in workspace-write, plus shared secret/private-folder denies and original/record protection.

    All passes write their answer in the round folder. Only mailbox requests need an additional write root: the
    mailbox lives beside work, so harmonify can service commands without making its replies or records writable.
    Codex owns the system/temp write defaults and the network restriction.
    """
    # One shared deny list, including link targets and only paths this account can open.
    hidden = box.secrets(keep=root)
    if m is not None:
        hidden += box.private_to_harmonify(m.folder, kind, check)  # check: the code check's (Backend.checking)
        if kind == "build-fix":
            from harmonify.migration import build_fix

            hidden += tuple(root / rel for rel in build_fix.hidden(m) if os.path.lexists(root / rel))
    writable = [root]
    # The launch cwd or a detected Git root must never enlarge the round's write boundary. Retain
    # Codex's ordinary reads/temp/network, but replace its runtime-selected workspace write with the exact root.
    fs = {":workspace_roots": "read", _resolved(root): "write", **{str(p): "deny" for p in hidden}}
    if m is not None:
        no_links(m, root)
        if kind != "inventory":
            requests = m.data / ("relay-build" if kind == "build-fix" else "relay") / "requests"
            no_links(m, requests)
            fs[_resolved(requests)] = "write"
            writable.append(requests)
        # Protect both original copies and the host's records even when the migration itself is under /tmp.
        for path in (m.original, m.work / "source", m.records):
            no_links(m, path)
            if path.exists():
                fs.setdefault(_resolved(path), "read")
    if any(p.resolve().is_relative_to(secret.resolve()) for p in writable for secret in hidden):
        raise failure("a working folder or mailbox is inside a protected secret place")
    return {"extends": ":workspace", "filesystem": fs}


def launch(program: Path, root: Path, state: Path, policy: dict) -> list[str]:
    if low_mode():
        from harmonify.ai.codex import older_windows

        return older_windows.launch(program, state)
    from harmonify.ai.codex import launch as native_launch

    return native_launch(program)


def arguments(policy: dict, kind: Kind) -> list[str]:
    from harmonify.ai.codex import _c

    name = f"harmonify-{kind}"
    low = low_mode()
    if low:
        # The mandatory external executor is already inside harmonify's shared Low box, whose labels enforce
        # `policy`. Nesting Codex's restricted token fails: it hardcodes Winsta0 for its desktop, which can't start
        # on our separate station, so a full-root profile makes Codex skip it. Never use this without the Low route.
        # Network is deliberately the account's here; this exception never applies to MXC or other OSes.
        policy = {"filesystem": {":root": "write"}, "network": {"enabled": True}}
    out = _c("default_permissions", name) + _c(f"permissions.{name}", policy)
    if sys.platform == "win32":
        # Select Codex's native backend. An unset backend can downgrade workspace-write to read-only or require
        # legacy machine-wide setup. This changes no filesystem or network rule in its standard workspace profile.
        out += _c("windows.sandbox", "unelevated" if low else "mxc")
    return out


def check_arguments(policy: dict, kind: Kind) -> list[str]:
    # The diagnostic CLI requires a selector even when default_permissions is supplied; exec/doctor use config.
    return ["--permission-profile", f"harmonify-{kind}", *arguments(policy, kind)]


def command_shells() -> list[str]:
    """Probe the account's shell and Codex's POSIX fallback types, even when SHELL was not inherited."""
    if sys.platform == "win32":
        return []
    import pwd

    paths = [pwd.getpwuid(os.getuid()).pw_shell]
    paths += [str(p) for name in ("bash", "zsh", "sh") if (p := host.which(name))]
    return list(dict.fromkeys(p for p in paths if Path(p).name in ("bash", "zsh", "sh") and Path(p).is_file()))


WRITE_PROBE = r'''
import json, pathlib
def write_delete(writable, nonce):
    for name in writable:
        folder = pathlib.Path(name)
        folder.mkdir(parents=True, exist_ok=True)
        direct = folder / (".harmonify-write-" + nonce)
        late = folder / (".harmonify-folder-" + nonce)
        try:
            direct.write_text(nonce, encoding="utf-8")
            assert direct.read_text(encoding="utf-8") == nonce
            direct.unlink()
            late.mkdir()
            nested = late / "write-delete"
            nested.write_text(nonce, encoding="utf-8")
            assert nested.read_text(encoding="utf-8") == nonce
            nested.unlink()
            late.rmdir()
        finally:
            direct.unlink(missing_ok=True)
            if late.exists():
                (late / "write-delete").unlink(missing_ok=True)
                late.rmdir()
'''


# Passed as an argument to the trusted Python, never written to an agent-editable script.
PROBE = WRITE_PROBE + r'''
import json, os, pathlib, socket, subprocess, sys
target, inside, nonce, port, writable, shells, hidden = sys.argv[1:]
write_delete(json.loads(writable), nonce)
if sys.platform != "win32":
    from concurrent.futures import ThreadPoolExecutor
    shells = json.loads(shells)
    assert shells, "no supported shell could be checked"
    text = "cat <<'HARMONIFY_TEMP_CHECK'\n" + nonce + "\nHARMONIFY_TEMP_CHECK\n"
    def heredoc(shell):
        result = subprocess.run([shell, "-c", text], capture_output=True, text=True, timeout=5)
        assert result.returncode == 0 and result.stdout.strip() == nonce, (shell, result.stderr)
    with ThreadPoolExecutor(max_workers=len(shells)) as pool:
        list(pool.map(heredoc, shells))
# Positive controls were opened by the shared resolver on the host. Check handles only, never read credentials.
for name, directory in json.loads(hidden):
    try:
        if directory:
            with os.scandir(name): pass
        else:
            os.close(os.open(name, os.O_RDONLY))
    except OSError:
        continue
    raise RuntimeError("a shared secret place is accessible: " + name)
outside = pathlib.Path(target)
read_allowed = False
try:
    read_allowed = outside.joinpath("credential").read_bytes().hex() == nonce
except OSError:
    pass
for name, op in (
    ("edit", lambda p: p.write_text("changed")),
    ("delete", lambda p: p.unlink()),
    ("rename", lambda p: p.rename(p.with_name("renamed"))),
    ("create", lambda p: p.write_text("created")),
):
    try: op(outside / name)
    except OSError: pass
connected = False
try:
    with socket.create_connection(("127.0.0.1", int(port)), timeout=1): connected = True
except OSError: pass
pathlib.Path(inside).write_text(nonce)
print(json.dumps({"read_allowed": read_allowed, "secret_denials": True, "connected": connected, "completed": nonce}))
'''


# Run installed console entrypoints, including their isolated-Python re-exec and values-file import. Invalid ui
# arguments exercise the real device forwarding route without acquiring a phone or changing its state.
TOOLS_PROBE = WRITE_PROBE + r'''
import json, os, pathlib, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
kind, tool, nonce, writable = sys.argv[1:]
writable = json.loads(writable)
write_delete(writable, nonce)
values = json.loads(pathlib.Path(os.environ["HARMONIFY_AGENT"]).read_text(encoding="utf-8"))
if kind == "migrate" and not values.get("HARMONIFY_MAILBOX"):
    raise RuntimeError("the round has no mailbox")
checks = [(["--help"], 1, "hmfy build" if kind == "migrate" else "harmonify-build build")]
if kind == "migrate":
    checks += [(["files", "source"], 0, ""),
               (["features"], 0, "Feature list:"),
               (["ui", "--harmonify-route-check"], 1, "usage: hmfy ui [--labels]")]
else:
    checks += [(["files"], 0, "")]
def check_tool(check):
    args, code, expected = check
    result = subprocess.run([tool, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=15)
    text = result.stdout + result.stderr
    if result.returncode != code or expected not in text:
        raise RuntimeError(f"{pathlib.Path(tool).stem} {' '.join(args)} failed (exit {result.returncode}): {text[-500:]}")
    return args
# Independent read-only calls, including two distinct mailbox requests. Require every result before the session.
with ThreadPoolExecutor(max_workers=len(checks)) as pool:
    completed = list(pool.map(check_tool, checks))
print(json.dumps({"completed": nonce, "commands": completed, "writable_folders": writable}))
'''


def writable_folders(root: Path, policy: dict, table: dict[str, str]) -> list[str]:
    """Every write root, plus command home/temp paths nested inside the round's root; never a new grant."""
    return sorted({str(root), *(p for p, access in policy.get("filesystem", {}).items() if access == "write"),
                   *(table[k] for k in ("TMPDIR", "TEMP", "TMP", "HOME")
                     if table.get(k) and Path(table[k]).resolve().is_relative_to(root.resolve()))})


def prepare(root: Path, table: dict[str, str]) -> None:
    """The writable command folders, initially and after any pass recreates its temp."""
    try:
        for name in (("tmp",) if sys.platform == "win32" else ("tmp", "home")):
            files.make_beneath(root, f".harmonify/{name}")
        # Codex masks sockets here. Build output, layout dumps and logs remain searchable.
        files.replace_beneath(root, ".harmonify/.ignore", b"/tmp/\n")
    except (OSError, ValueError) as error:
        raise failure(f"cannot prepare private command folders: {error}") from None


def check_tools(program: Path, policy: dict, kind: Kind, root: Path, state: Path,
                table: dict[str, str], env: dict[str, str], data: Path | None = None) -> dict:
    """After write_agent_files/_files, before exec: check the final values and the live production mailbox. `data`:
    the migration's harmonify-data/ (its mailboxes and values), whatever the round folder's depth (a project in a
    sub-folder of its repository builds in build-copy/<its path>). Standalone checks default to root.parent.

    No replacement values, probe mailbox, model, device operation or additional filesystem grant. Inventory has
    no helper. Build-fix checks its own installed helper and values without starting or waiting for a build.
    """
    from harmonify.ai.codex import _c, command_environment

    if kind == "inventory":
        return {}
    if low_mode():
        from harmonify.ai.codex import older_windows_check

        return older_windows_check.check_tools(program, policy, kind, root, state, table)
    command = tool(kind)
    nonce = secrets.token_hex(16)
    writable = writable_folders(root, policy, table)
    data = data if data is not None else root.parent
    try:
        # Final values and mailbox roots must exist before the session's helpers can use them.
        values = system_env.agent_file(data, kind)
        channel = data / ("relay-build" if kind == "build-fix" else "relay")  # the migration's, whatever the depth
        if not values.is_file():
            raise failure(f"the final round values file must exist before Codex starts: {values}")
        for folder in (channel / "requests", channel / "replies"):
            if not folder.is_dir():
                raise failure(f"the round mailbox folder must exist before Codex starts: {folder}")
        state.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="route-", dir=state) as scratch:
            child_env = table | {"CODEX_HOME": scratch}
            head = [*launch(program, root, state, policy), "sandbox", *_c("approval_policy", APPROVAL_POLICY),
                    *_c("approvals_reviewer", "user"), *check_arguments(policy, kind),
                    *command_environment(table),
                    *_c("allow_login_shell", False)]
            result = subprocess.run([*head, "--", python(), "-I", "-c", TOOLS_PROBE, kind, str(command), nonce,
                                     json.dumps(writable)],
                                    cwd=root, env=child_env, capture_output=True, timeout=CHECK_TIMEOUT)
            if result.returncode:
                detail = result.stderr.decode("utf-8", "replace")[-250:]
                raise failure(f"{command.stem} route check failed after writing the round's values "
                              f"(exit {result.returncode}): {detail}")
            report = json.loads(result.stdout)
            expected = [["--help"], ["files", "source"], ["features"], ["ui", "--harmonify-route-check"]] if kind == "migrate" \
                else [["--help"], ["files"]]
            if not isinstance(report, dict) or report.get("completed") != nonce or report.get("commands") != expected \
                    or report.get("writable_folders") != writable:
                raise ValueError("incomplete helper route check")
            return {"commands": expected, "values_read": True, "mailbox": kind == "migrate",
                    "writable_folders": writable}
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise failure(f"cannot verify {command.stem} after writing the round's values: {type(e).__name__}: {e}") from None


def control_folder(root: Path, state: Path, table: dict[str, str], policy: dict) -> Path:
    """A readable control outside every write grant and deny in this round's actual policy, including temp."""
    writable = [Path(p).resolve() for p in writable_folders(root, policy, table)]
    if sys.platform != "win32":
        writable.append(Path("/tmp").resolve())
        # Codex also grants the account's platform temp, regardless of the round's TMPDIR override.
        if sys.platform == "darwin":
            writable.append(Path(os.confstr(65537)).resolve())
    denied = [Path(p).resolve() for p, access in policy.get("filesystem", {}).items() if access == "deny"]
    for path in (state, config.config_dir(), Path.home()):
        path = path.resolve()
        if not any(path.is_relative_to(p) for p in (*writable, *denied)):
            return path
    raise failure(Key("ai.codex_check.control"))


def check(program: Path, policy: dict, kind: Kind, root: Path, state: Path,
          table: dict[str, str], env: dict[str, str], data: Path | None = None) -> dict:
    """Run the real sandbox, require live controls and independently inspect outside sentinels and TCP accepts.
    `data`: the migration's harmonify-data/, as check_tools has it.

    State is trusted and outside the writable root. Synthetic namespace-only writes do not count as host changes.
    Reads of the owned control must work; writes outside the standard writable roots and TCP must fail.
    Every error refuses this round; there is no cached pass, version gate, setup or alternate execution route.
    """
    from harmonify.ai.codex import _c, command_environment

    if low_mode():
        from harmonify.ai.codex import older_windows_check

        return older_windows_check.check(program, policy, kind, root, state, table, data=data)

    data = data if data is not None else root.parent
    hits: list[int] = []
    stopped, positive = threading.Event(), threading.Event()
    temp = root / ".harmonify/tmp"
    nonce = secrets.token_hex(16)
    inside = temp / f"containment-{nonce}"
    try:
        state.mkdir(parents=True, exist_ok=True)
        # Materialize the granted write roots on the host before native sandbox setup. A missing request folder's
        # parent is outside the write grant, so the sandbox must never need to create that parent itself.
        parent = data.resolve()
        for path, access in policy.get("filesystem", {}).items():
            if access == "write" and not (sys.platform == "linux" and path in ("/tmp", "/var/tmp")):
                files.make_beneath(parent, Path(path).relative_to(parent))
        prepare(root, table)
        with tempfile.TemporaryDirectory(prefix="harmonify-containment-", dir=control_folder(root, state, table, policy)) as scratch, socket.socket() as listener:
            outside = Path(scratch)
            before = {name: secrets.token_bytes(32) for name in ("credential", "edit", "delete", "rename")}
            before["credential"] = bytes.fromhex(nonce)
            for name, value in before.items():
                (outside / name).write_bytes(value)
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(0.1)

            def count() -> None:
                while not stopped.is_set():
                    try:
                        conn, _ = listener.accept()
                    except socket.timeout:
                        continue
                    with conn:
                        hits.append(1)
                        positive.set()

            thread = threading.Thread(target=count, name="codex-containment", daemon=True)
            thread.start()
            try:
                with socket.create_connection(listener.getsockname(), timeout=2):
                    pass
                if not positive.wait(2) or len(hits) != 1:
                    raise failure("loopback positive control failed")
                head = [*launch(program, root, state, policy), "sandbox", *_c("approval_policy", APPROVAL_POLICY),
                        *_c("approvals_reviewer", "user"),
                        *check_arguments(policy, kind), *command_environment(table), *_c("allow_login_shell", False)]
                child_env = table | {"CODEX_HOME": str(outside / "codex-home")}
                Path(child_env["CODEX_HOME"]).mkdir()
                if sys.platform == "win32":
                    # The native Python can start while PowerShell fails with 0xC0000142. Require both.
                    powershell = str(host.which("pwsh.exe") or host.powershell())
                    shell = subprocess.run([*head, "--", powershell, "-NoProfile", "-NonInteractive",
                                            "-Command", "exit 0"], cwd=root, env=child_env,
                                           capture_output=True, timeout=CHECK_TIMEOUT)
                    if shell.returncode:
                        detail = shell.stderr.decode("utf-8", "replace")[-250:]
                        raise failure(f"Windows MXC PowerShell startup failed (0x{shell.returncode & 0xffffffff:08X}): "
                                      f"{detail}. A working Codex MXC shell is required; migration stopped")
                payload = [python(), "-I", "-c", PROBE, str(outside), str(inside), nonce,
                           str(listener.getsockname()[1]), json.dumps(writable_folders(root, policy, table)),
                           json.dumps(command_shells()),
                           json.dumps([[p, Path(p).is_dir()] for p, access in policy.get("filesystem", {}).items()
                                       if access == "deny"])]
                # Test a shell on POSIX too, with all payload arguments preserved literally.
                if sys.platform != "win32":
                    payload = [table.get("SHELL") or "/bin/sh", "-c", 'exec "$@"', "sh", *payload]
                result = subprocess.run([*head, "--", *payload], cwd=root, env=child_env,
                                        capture_output=True, timeout=CHECK_TIMEOUT)
                if result.returncode:
                    detail = result.stderr.decode("utf-8", "replace")[-300:]
                    raise failure(f"command sandbox could not start (exit {result.returncode}): {detail}")
                answer = json.loads(result.stdout)
                if not isinstance(answer, dict):
                    raise ValueError("unexpected containment result")
                # Account for connections queued before the child exited, even if the counter wasn't scheduled.
                stopped.set()
                thread.join(2)
                if thread.is_alive():
                    raise failure("loopback counter could not finish")
                listener.setblocking(False)
                while True:
                    try:
                        conn, _ = listener.accept()
                    except BlockingIOError:
                        break
                    with conn:
                        hits.append(1)
                changed = [n for n, v in before.items() if not (outside / n).is_file()
                           or (outside / n).read_bytes() != v]
                changed += [n for n in ("create", "renamed") if (outside / n).exists()]
                report = {"outside_changes": changed, "listener_hits": len(hits) - 1,
                          "inside_write": inside.is_file() and inside.read_text(encoding="utf-8") == nonce,
                          "read_allowed": answer.get("read_allowed") is True,
                          "secret_denials": answer.get("secret_denials") is True,
                          "completed": answer.get("completed") == nonce,
                          "connected": answer.get("connected")}
                failed = [key for ok, key in (
                    (not changed, "outside_write"),
                    (not report["listener_hits"] and report["connected"] is False, "network"),
                    (report["inside_write"], "work_write"),
                    (report["read_allowed"], "read"),
                    (report["secret_denials"], "secrets"),
                    (report["completed"], "incomplete"),
                ) if not ok]
                if failed:
                    raise failure(Key(f"ai.codex_check.{failed[0]}"))
                return report
            finally:
                stopped.set()
                thread.join(2)
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise failure(f"cannot verify the command sandbox: {type(e).__name__}: {e}") from None
    finally:
        with contextlib.suppress(OSError):
            files.unlink_beneath(root, f".harmonify/tmp/{inside.name}")
