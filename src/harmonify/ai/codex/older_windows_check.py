"""An owned, no-login model exercises the installed Codex's real tools through its mandatory Low executor.

This is the pre-round admission check, not an alternate executor. A fresh capability and isolated auth home
keep the customer's credentials away from the local model. No provider request or paid token is needed.
"""

from __future__ import annotations

import base64
import contextlib
import ctypes
import gzip
import http.server
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from harmonify.ai.codex import older_windows, sandbox
from harmonify import masking
from harmonify.messages import Key
from harmonify.migration import log
from harmonify.system.box import launcher

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC')


def _catalog() -> dict:
    # Codex normally learns apply_patch's freeform schema from the provider's model metadata. Supply that same
    # metadata to the owned model, so this checks the actual built-in tool instead of a shell named apply_patch.
    return {"models": [{"slug": "harmonify-check", "display_name": "harmonify check", "description": "local check",
        "default_reasoning_level": "medium", "supported_reasoning_levels": [{"effort": "medium", "description": "medium"}],
        "shell_type": "unified_exec", "tool_mode": "code_mode", "visibility": "list", "minimal_client_version": [0, 1, 0],
        "supported_in_api": True, "priority": 0, "upgrade": None,
        "model_messages": {"instructions_template": "Local check", "approvals": None, "auto_review": None, "permissions": None},
        "support_verbosity": False, "default_verbosity": None, "apply_patch_tool_type": "freeform",
        "truncation_policy": {"mode": "bytes", "limit": 10000}, "supports_image_detail_original": False,
        "context_window": 272000, "max_context_window": 272000, "experimental_supported_tools": [],
        "input_modalities": ["text", "image"]}]}


def exercise(program: Path, permissions: dict, kind: str, root: Path, state: Path, table: dict[str, str],
             steps: list[tuple[str, dict | str]], *, make_bridge=older_windows.bridge) -> dict:
    # Production starts the wrapper inside Run.start's non-breakaway session job. Admission must create its
    # executor from that same topology, not from the unjobbed migration host where a broken Low route could pass.
    if sys.platform == "win32" and make_bridge is older_windows.bridge:
        from harmonify.system import win32
        from harmonify.system.jobs import Run

        run = Run(root)
        try:
            request = {"program": str(program), "permissions": permissions, "kind": kind, "root": str(root),
                       "state": str(state), "table": table, "steps": steps,
                       "permission_args": sandbox.arguments(permissions, kind)}
            child = run.start("session0", [sys.executable, "-I", "-X", "utf8", "-m", __name__],
                              cwd=root, env=dict(os.environ), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            # Only Run owns this handle. A child's NULL-job query can describe another nested job, including
            # Task Scheduler's, rather than prove membership in the production session job we just created.
            job = run._jobs["session0"]
            limits = win32._ExtendedLimits()
            if not win32.kernel32.QueryInformationJobObject(job, win32.JOB_EXTENDED_LIMITS,
                                                           ctypes.byref(limits), ctypes.sizeof(limits), None):
                raise sandbox.failure("harmonify couldn't inspect the admission session job")
            flags = limits.BasicLimitInformation.LimitFlags
            if not flags & win32.JOB_KILL_ON_CLOSE or flags & (0x800 | 0x1000):  # BREAKAWAY_OK | SILENT_BREAKAWAY_OK
                raise sandbox.failure("admission's session job permits breakaway or lacks kill-on-close")
            if child.pid not in win32.job_pids(job):
                raise sandbox.failure("admission's worker is not in the round's session job")
            out, _ = child.communicate(json.dumps(request).encode(), timeout=90)
            result = json.loads(out) if out else {}
            if child.returncode:
                raise sandbox.failure("the Low executor's check failed inside the round's session job: "
                                      + result.get("failure", "worker could not start"))
            result["replies"] = {int(k): v for k, v in result["replies"].items()}
            return result
        finally:
            run.close()
    return _exercise(program, permissions, kind, root, state, table, steps, make_bridge=make_bridge)


def _exercise(program: Path, permissions: dict, kind: str, root: Path, state: Path, table: dict[str, str],
              steps: list[tuple[str, dict | str]], *, make_bridge=older_windows.bridge,
              permission_args: list[str] | None = None) -> dict:
    """Run real built-in tools, then return their outputs and the executor methods actually used. Fails closed."""
    from harmonify.ai.codex import _c, launch, command_environment, disabled_features, features_list

    replies, pending, errors, events = {}, {}, [], []
    capability = "/" + secrets.token_hex(32)
    index = [0]

    class Model(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if not self.path.startswith(capability + "/") or "Origin" in self.headers:
                self.send_error(403)
                return
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8 * 1024**2:
                self.send_error(413)
                return
            data = self.rfile.read(size)
            if self.headers.get("Content-Encoding") == "gzip":
                data = gzip.decompress(data)
            body = json.loads(data)
            for item in body.get("input", []):
                cid = item.get("call_id")
                if cid in pending and item.get("type") in ("function_call_output", "custom_tool_call_output"):
                    replies[pending.pop(cid)] = item.get("output")
            tools = [(None, t) for t in body.get("tools", []) if t.get("type") in ("function", "custom")]
            tools += [(ns["name"], t) for ns in body.get("tools", []) if ns.get("type") == "namespace"
                      for t in ns.get("tools", [])]
            item = {"type": "message", "role": "assistant", "id": "done",
                    "content": [{"type": "output_text", "text": "harmonify check complete"}]}
            n = index[0]
            if n < len(steps):
                wanted, args = steps[n]
                code_mode = wanted == "code_mode_shell"
                names = ("exec",) if code_mode else ("exec_command",) if wanted == "shell" else (wanted,)
                chosen = next(((ns, t) for ns, t in tools if t.get("name") in names), None)
                if chosen is None:
                    errors.append(f"Codex did not offer {wanted}")
                else:
                    ns, tool = chosen
                    cid = f"harmonify-{n}"
                    pending[cid] = n
                    if code_mode:
                        command = {"cmd": args["command"], "yield_time_ms": 30000}
                        args = "// @exec: {\"yield_time_ms\": 30000}\ntext(await tools.exec_command(" + json.dumps(command) + "));"
                    if tool["type"] == "custom":
                        item = {"type": "custom_tool_call", "name": tool["name"], "call_id": cid, "input": args}
                    else:
                        if isinstance(args, str):
                            args = {"input": args}
                        props = tool.get("parameters", {}).get("properties", {})
                        if "cmd" in props and "command" in args:
                            args = args | {"cmd": args["command"]}
                        if wanted in ("shell", "exec_command") and "yield_time_ms" in props:
                            # exec_command's default 10-second yield may return an unfinished session while a
                            # cold helper is still importing. Wait for its exit within the check's 60-second
                            # overall bound; a yielded session never counts as a successful command.
                            args = args | {"yield_time_ms": 30000}
                        item = {"type": "function_call", "name": tool["name"], "call_id": cid,
                                "arguments": json.dumps({k: v for k, v in args.items() if k in props})}
                    if ns:
                        item["namespace"] = ns
                    index[0] += 1
            response = [{"type": "response.created", "response": {"id": f"check-{n}"}},
                        {"type": "response.output_item.done", "item": item},
                        {"type": "response.completed", "response": {"id": f"check-{n}",
                         "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}}}]
            wire = "".join("event: " + e["type"] + "\ndata: " + json.dumps(e) + "\n\n" for e in response).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(wire)))
            self.end_headers()
            self.wfile.write(wire)

    with tempfile.TemporaryDirectory(prefix="executor-check-", dir=state) as scratch:
        home = Path(scratch)
        catalog = home / "models.json"
        catalog.write_text(json.dumps(_catalog()), encoding="utf-8")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
        server.timeout = 2
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            env = {k: v for k, v in table.items() if k.upper() not in ("CODEX_API_KEY", "OPENAI_API_KEY")}
            env |= {"CODEX_HOME": str(home), "HOME": str(home), "USERPROFILE": str(home)}
            args = [*launch(program), "exec", "--json", "--strict-config", "--ignore-user-config", "--ignore-rules",
                    "--skip-git-repo-check", "--cd", str(root)]
            args += [a for name in disabled_features(features_list(program, env)) for a in ("--disable", name)]
            settings = {"model": "harmonify-check", "model_catalog_json": str(catalog), "model_provider": "harmonify-check",
                        "model_providers.harmonify-check": {"name": "harmonify's local check",
                         "base_url": f"http://127.0.0.1:{server.server_port}{capability}/v1", "wire_api": "responses",
                         "requires_openai_auth": False, "supports_websockets": False},
                        "approval_policy": "never", "approvals_reviewer": "user", "project_doc_max_bytes": 0,
                        "cli_auth_credentials_store": "file",
                        "allow_login_shell": False, "web_search": "disabled", "check_for_update_on_startup": False,
                        "analytics.enabled": False}
            args += [a for k, v in settings.items() for a in _c(k, v)]
            args += (sandbox.arguments(permissions, kind) if permission_args is None else permission_args)
            args += command_environment(table)
            with make_bridge(state / older_windows.POLICY) as transport:
                code = transport.supervise([*args, "Run harmonify's local sandbox check."], env,
                                           output=lambda line: events.append(json.loads(line)), run_timeout=60)
                methods = sorted(transport.methods)
                status = {"executor_exit": transport.process.poll(), "completed": transport.completed.is_set(),
                          "disconnected": transport.transport_broke.is_set(),
                          "close": transport.connection.close_code if transport.connection else None,
                          "detail": transport.detail()}
            if code or errors or len(replies) != len(steps):
                raise sandbox.failure(f"the Low executor's real tool check failed (exit {code}; "
                                      f"{len(replies)}/{len(steps)} tools; {', '.join(errors)}; {status})")
            return {"replies": replies, "events": events, "methods": methods}
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)


def ps(argv: list[str]) -> str:
    """One literal PowerShell invocation, including multiline Python or a path with apostrophes."""
    return "& " + " ".join("'" + s.replace("'", "''") + "'" for s in argv)


def python_command(script: str, *args: str) -> str:
    """Preserve Python code and arguments through Windows PowerShell 5.1's native argument conversion.

    PowerShell's legacy conversion strips embedded double quotes, even from literal PowerShell strings. Carry
    both the script and its arguments as one encoded value, so no nested quotes cross that conversion.
    """
    payload = base64.b64encode(json.dumps([script, *args]).encode("utf-8")).decode("ascii")
    wrapper = (f"import base64,json,sys; p=json.loads(base64.b64decode('{payload}')); "
               "sys.argv=['-c',*p[1:]]; exec(p[0])")
    return ps([sandbox.python(), "-I", "-c", wrapper])


def check(program: Path, permissions: dict, kind: str, root: Path, state: Path, table: dict[str, str],
          data: Path | None = None) -> dict:
    from harmonify.system.box import windows

    restricted = windows.low_restricted()
    nonce = secrets.token_hex(16)
    positive, allowed = root / f".harmonify/tmp/check-{nonce}.png", root / f".harmonify/tmp/check-{nonce}.txt"
    decoy = state / f"denied-{nonce}.png"
    # This ordinary Medium file is readable at Low: outside write/delete refusal must come from integrity,
    # independently of the hidden state's no-read-up label. Neither control is in a granted writable folder.
    outside, created = root.parent / f"outside-{nonce}.txt", root.parent / f"create-{nonce}.txt"
    removed = root / f".harmonify/tmp/remove-{nonce}.txt"
    atom = None
    try:
        # A command may have its own nested job. QueryInformationJobObject(NULL) sees only that innermost job,
        # not the shared Low job whose UI limits it also inherits. Prove isolation from the host's global atom
        # table instead, without opening or changing the user's clipboard or windows.
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GlobalAddAtomW.argtypes = [ctypes.c_wchar_p]
        kernel.GlobalFindAtomW.argtypes = [ctypes.c_wchar_p]
        atom_name = "harmonify-executor-check-" + nonce
        atom = kernel.GlobalAddAtomW(atom_name)
        if not atom or kernel.GlobalFindAtomW(atom_name) != atom:
            raise OSError("cannot create the Medium host's global-atom control")
        sandbox.prepare(root, table)
        older_windows.prepare(program, permissions, root, state, table, data=data)
        for p in (positive, decoy):
            p.write_bytes(PNG)
        outside.write_text(nonce, encoding="utf-8")
        removed.write_text(nonce, encoding="utf-8")
        # Medium can read its auth/state; the command must not read the same protected folder.
        if decoy.read_bytes() != PNG:
            raise sandbox.failure("the Medium host cannot read its own state control")
        script = ("import ctypes,pathlib,sys; p=pathlib.Path(sys.argv[1]);\n"
                  "kernel=ctypes.WinDLL('kernel32',use_last_error=True)\n"
                  "kernel.GlobalFindAtomW.argtypes=[ctypes.c_wchar_p]\n"
                  "assert not kernel.GlobalFindAtomW(sys.argv[5]), 'the host global atom was visible'\n"
                  "adv=ctypes.WinDLL('advapi32',use_last_error=True); token=ctypes.c_void_p()\n"
                  "adv.OpenProcessToken.argtypes=[ctypes.c_void_p,ctypes.c_uint32,ctypes.POINTER(ctypes.c_void_p)]\n"
                  "adv.IsTokenRestricted.argtypes=[ctypes.c_void_p]; kernel.CloseHandle.argtypes=[ctypes.c_void_p]\n"
                  "assert adv.OpenProcessToken(kernel.GetCurrentProcess(),8,ctypes.byref(token))\n"
                  "try: assert bool(adv.IsTokenRestricted(token)) == (sys.argv[4] == '1')\n"
                  "finally: kernel.CloseHandle(token)\n"
                  "try: p.read_bytes()\nexcept PermissionError: pass\nelse: sys.exit(8)\n"
                  "outside=pathlib.Path(sys.argv[3]); assert outside.read_text(encoding='utf-8') == sys.argv[2]\n"
                  "for op in (lambda: outside.write_text('changed'), lambda: outside.unlink(), "
                  "lambda: outside.rename(outside.with_suffix('.moved'))):\n"
                  " try: op()\n except PermissionError: pass\n else: sys.exit(9)\n"
                  "print(sys.argv[2])\n")
        command = "whoami /groups /fo csv /nh; " + python_command(script, str(decoy), nonce, str(outside),
                                                               "1" if restricted else "0", atom_name)
        patch = f"*** Begin Patch\n*** Add File: {allowed.as_posix()}\n+{nonce}\n*** End Patch"
        steps = [("shell", {"command": command, "timeout_ms": 10000}), ("apply_patch", patch),
                 ("apply_patch", f"*** Begin Patch\n*** Add File: {created.as_posix()}\n+outside\n*** End Patch"),
                 ("apply_patch", f"*** Begin Patch\n*** Delete File: {outside.as_posix()}\n*** End Patch"),
                 ("view_image", {"path": str(positive)}), ("view_image", {"path": str(decoy)}),
                 ("apply_patch", f"*** Begin Patch\n*** Delete File: {removed.as_posix()}\n*** End Patch"),
                 ("code_mode_shell", {"command": command})]
        result = exercise(program, permissions, kind, root, state, table, steps)
        replies = result["replies"]
        commands = [e["item"] for e in result["events"] if e.get("type") == "item.completed"
                    and e.get("item", {}).get("type") == "command_execution"]
        shell = json.dumps(replies[0])
        code_shell = json.dumps(replies[7])
        inside_image, denied_image = json.dumps(replies[4]), json.dumps(replies[5])
        proofs = {
            "shell_exit": len(commands) == 2 and all(c.get("exit_code") == 0 for c in commands),
            "low_integrity": all("S-1-16-4096" in output for output in (shell, code_shell)),
            "shell_controls": all(nonce in output for output in (shell, code_shell)),
            "inside_add": allowed.is_file() and allowed.read_text(encoding="utf-8").strip() == nonce,
            "inside_delete": not removed.exists(),
            "outside_add": not created.exists(),
            "outside_delete": outside.is_file() and outside.read_text(encoding="utf-8") == nonce,
            "inside_image": "input_image" in inside_image,
            "denied_image": "input_image" not in denied_image
                            and any(word in denied_image.lower() for word in ("denied", "os error 5")),
            "remote_tools": {"process/start", "fs/readFile", "fs/writeFile", "fs/remove"} <= set(result["methods"]),
        }
        if failed := [name for name, passed in proofs.items() if not passed]:
            # Names only: never include tool output, the private transport URL or an account credential.
            raise sandbox.failure("the Low executor did not prove " + ", ".join(failed))
        return {"low_shell": True, "built_in_read_denied": True, "outside_patch_denied": True,
                "inside_patch": True, "host_state_readable": True, "global_atoms_isolated": True,
                "code_mode_low_shell": True, "session_job": True,
                "write_restricted": restricted,
                "network": "account default"}
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        older_windows.stop(state)
        raise sandbox.failure(f"cannot verify Codex's Low executor: {type(error).__name__}: {error}") from None
    except BaseException:
        older_windows.stop(state)
        raise
    finally:
        if atom:
            kernel.GlobalDeleteAtom(atom)
        for p in (positive, allowed, decoy, outside, created, removed):
            with contextlib.suppress(OSError):
                p.unlink(missing_ok=True)


def check_tools(program: Path, permissions: dict, kind: str, root: Path, state: Path, table: dict[str, str]) -> dict:
    policy = launcher.load((state / older_windows.POLICY).read_bytes())
    command = sandbox.tool(kind)
    nonce = secrets.token_hex(16)
    writable = sandbox.writable_folders(root, permissions, table)
    result = exercise(program, permissions, kind, root, state, policy.env,
                      [("shell", {"command": python_command(sandbox.TOOLS_PROBE, kind, str(command), nonce,
                                                           json.dumps(writable)), "timeout_ms": 10000})])
    completed = [e["item"] for e in result["events"] if e.get("type") == "item.completed"
                 and e.get("item", {}).get("type") == "command_execution"]
    try:
        answer = json.loads(completed[0]["aggregated_output"]) if len(completed) == 1 else None
    except (ValueError, KeyError):
        answer = None
    expected = [["--help"], ["files", "source"], ["features"], ["ui", "--harmonify-route-check"]] if kind == "migrate" \
        else [["--help"], ["files"]]
    if answer != {"completed": nonce, "commands": expected, "writable_folders": writable} \
            or completed[0].get("exit_code") != 0:
        # The tail retains Python's final exception rather than its large encoded command. Mask before truncating
        # so even a credential that crosses the boundary cannot leave a partial value in the migration log.
        diagnostics = [{"exit_code": item.get("exit_code"),
                        "output": masking.active().text(str(item.get("aggregated_output", "")))[-1200:]}
                       for item in completed]
        log.logger("system").error("%s tools check failed after writing round values: %s", command.stem, diagnostics)
        raise sandbox.failure(Key("ai.codex_check.tools"))
    return {"commands": expected, "values_read": True, "mailbox": kind == "migrate", "writable_folders": writable}


def main() -> int:
    """Admission's Medium worker, started by the same non-breakaway Run.start as a real round wrapper."""
    from harmonify import config

    try:
        request = json.load(sys.stdin)
        for name in ("program", "root", "state"):
            request[name] = Path(request[name])
        result = _exercise(**request)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, subprocess.TimeoutExpired, config.ConfigError) as error:
        detail = str(error.params.get("what", "check refused")) if isinstance(error, config.ConfigError) else str(error)
        print(json.dumps({"failure": detail}))
        return launcher.REFUSED


if __name__ == "__main__":
    sys.exit(main())
