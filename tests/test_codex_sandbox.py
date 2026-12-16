"""Mandatory native sandbox boundaries, including a sessionless canary against the installed Codex."""

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from box_env import check as check_environment

from harmonify import config, messages
from harmonify.ai import codex
from harmonify.ai.claude_code import ClaudeCode
from harmonify.ai.codex import sandbox
from harmonify.migration import agent_loop
from harmonify.migration import git_history
from harmonify.migration import layout
from harmonify.migration.relay import Mailbox, forwarder
from harmonify.system import env as system_env
from harmonify.system import box, files, host
from test_codex import migration, notes, standin  # noqa: F401

REAL = Path(os.environ.get("HARMONIFY_TEST_CODEX") or shutil.which("codex") or "missing-codex")
CLAUDE_CHECK_COMMANDS = ClaudeCode.check_commands  # isolate replaces the ordinary tests' real session hook.


def settings(argv):
    result = {}
    for i, arg in enumerate(argv):
        if arg == "-c":
            key, _, value = argv[i + 1].partition("=")
            result[key] = tomllib.loads("v=" + value)["v"]
    return result


def ready_tools(root, kind="migrate"):
    root.mkdir(parents=True, exist_ok=True)
    agent_loop.write_values(root.parent, kind, {})
    channel = root.parent / ("relay-build" if kind == "build-fix" else "relay")
    for name in ("requests", "replies"):
        (channel / name).mkdir(parents=True, exist_ok=True)


@pytest.fixture
def outside_temp(monkeypatch):
    # The standard sandbox writes all of /tmp. A write-denial control must live elsewhere, even with pytest's
    # default /tmp basetemp, and must never fall back to this account's real settings or home.
    with tempfile.TemporaryDirectory(prefix="cx-control-", dir=Path(__file__).resolve().parents[1]) as owned:
        folder = Path(owned).resolve()
        monkeypatch.setattr(config, "config_dir", lambda: folder)
        yield folder


@pytest.mark.parametrize("kind", ["migrate", "build-fix", "inventory"])
def test_every_command_builder_inherits_codexs_standard_workspace(tmp_path, standin, monkeypatch, kind):  # noqa: F811
    m, b = migration(tmp_path), codex.Codex()
    # This builder test judges the standard profile with a stand-in Codex. Its secret spy must not intercept
    # the independent native MXC availability check; the real canaries below measure that backend.
    monkeypatch.setattr(sandbox, "low_mode", lambda: False)
    m.build_copy.mkdir()
    m.inventory.mkdir()
    # Ordinary reads inherit Codex; only the shared secret places are hidden. No finder overlay.
    monkeypatch.setattr(box, "toolchains", lambda *a: pytest.fail("Codex must not discover read roots"))
    protected = tmp_path / "decoy-secret"
    protected.write_text("owned control")
    def hidden(*, keep):
        assert keep in (m.inventory, m.work, m.build_copy)
        return (protected,)
    monkeypatch.setattr(box, "secrets", hidden)
    (m.work / "source").mkdir()
    m.original.mkdir()
    m.records.mkdir()
    b.prepare_round(m, kind)
    argv = b.inventory_command(m, "model", "high", "p") if kind == "inventory" else b.command(m, "model", "high", kind)
    for cmd in (argv, notes(standin)[-1][2:]):
        assert not any("danger-full-access" in a for a in cmd)
        cfg = settings(cmd)
        policy = cfg[f"permissions.harmonify-{kind}"]
        # Keep Codex's default reads/temp/network; runtime cwd must not broaden the exact round write grant.
        root = {"inventory": m.inventory, "migrate": m.work, "build-fix": m.build_copy}[kind]
        expected = {"extends": ":workspace", "filesystem": {
            ":workspace_roots": "read", str(root): "write",
            str(protected): "deny", str(m.data / "codex"): "deny", str(m.data / "inventory-codex"): "deny",
            str(m.work / "source"): "read", str(m.original): "read", str(m.records): "read"}}
        if kind != "inventory":
            channel = m.data / ("relay-build" if kind == "build-fix" else "relay")
            expected["filesystem"][str(channel / "requests")] = "write"
        assert policy == expected
        assert cfg["shell_environment_policy.inherit"] == "all"
        assert "PATH" not in cfg["shell_environment_policy.set"]
        assert cfg["approval_policy"] == "never" and cfg["approvals_reviewer"] == "user"
    assert b.sandboxed


@pytest.mark.parametrize("kind", ["migrate", "build-fix", "inventory"])
def test_shared_private_subtrees_protect_other_rounds_without_hiding_this_round(tmp_path, monkeypatch, kind):
    m = migration(tmp_path / "Projects")
    other = layout.Migration(m.folder.parent / "Other_20261110-120000")
    monkeypatch.setattr(config, "migrations_path", lambda: m.folder.parent)
    for current in (m, other):
        for folder in (current.original, current.build_copy, current.records, current.work):
            folder.mkdir(parents=True, exist_ok=True)
        for name in ("agent", "relay", "relay-build", "claude", "codex", "inventory-codex", "git", "git-build"):
            (current.data / name).mkdir()
        layout.write_record(current, {"format": layout.FORMAT, "id": current.folder.name,
                                      "app": "A", "created": "2026-11-10T12:00:00Z"})
    root = {"migrate": m.work, "build-fix": m.build_copy, "inventory": m.inventory}[kind]
    policy = sandbox.profile(m, kind, REAL, root)["filesystem"]
    assert policy[str(root)] == "write"
    for current in (m, other):
        for private in (current.original, current.build_copy, current.records):
            assert policy.get(str(private)) == ("write" if private == root else "deny")
        needed = {"migrate": {"agent", "relay"}, "build-fix": {"agent", "relay-build"}, "inventory": set()}[kind]
        for name in ("agent", "relay", "relay-build", "claude", "codex", "inventory-codex", "git", "git-build"):
            assert policy.get(str(current.data / name)) == (None if current == m and name in needed else "deny")
        assert str(current.folder) not in policy and str(current.data) not in policy
    assert str(other.work) not in policy
    assert not any(root.is_relative_to(Path(p)) for p, access in policy.items() if access == "deny")


@pytest.mark.parametrize("kind", ["migrate", "build-fix", "inventory"])
@pytest.mark.parametrize("mxc_present", [False, True])
def test_windows_selects_its_required_box_without_an_unboxed_fallback(monkeypatch, kind, mxc_present):
    from harmonify.system.box import mxc

    monkeypatch.setattr(sandbox, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(mxc, "available", lambda: (mxc_present, "owned test"))
    cfg = settings(sandbox.arguments({"filesystem": {"decoy": "deny", "work": "write"}}, kind))
    assert cfg["windows.sandbox"] == ("mxc" if mxc_present else "unelevated")
    assert not any("danger-full-access" in str(v) for v in cfg.values())
    assert cfg[f"permissions.harmonify-{kind}"]["filesystem"] == (
        {"decoy": "deny", "work": "write"} if mxc_present else {":root": "write"})


@pytest.mark.parametrize("layout", ["standalone", "npm-direct", "npm-nested", "npm-hoisted"])
@pytest.mark.parametrize("triple", ["x86_64-pc-windows-msvc", "aarch64-pc-windows-msvc"])
@pytest.mark.parametrize("kind", ["migrate", "build-fix", "inventory"])
def test_commands_keep_codexs_bundled_path_without_overwriting_it(tmp_path, monkeypatch, layout, triple, kind):
    program = tmp_path / "codex.exe" if layout == "standalone" else tmp_path / "codex.cmd"
    program.touch()
    package = tmp_path / "node_modules/@openai/codex"
    arch = "arm64" if triple.startswith("aarch64") else "x64"
    vendors = {"npm-direct": package / "vendor",
               "npm-nested": package / f"node_modules/@openai/codex-win32-{arch}/vendor",
               "npm-hoisted": package.parent / f"codex-win32-{arch}/vendor"}
    commands = tmp_path / "codex-path" if layout == "standalone" else vendors[layout] / triple / "codex-path"
    commands.mkdir(parents=True)
    (commands / "rg.exe").touch()
    (commands / "rg.exe").chmod(0o755)
    monkeypatch.setattr(codex, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(system_env, "allowed", lambda: {"PATH": str(tmp_path / "other")})
    backend = codex.Codex()
    monkeypatch.setattr(backend, "program", lambda: program)
    monkeypatch.setattr(backend, "network_env", lambda: ({}, {}))
    table = backend._set_table(tmp_path / "round", kind)
    assert codex.command_path(program) == commands
    cfg = settings(codex.command_environment(table))
    assert cfg["shell_environment_policy.inherit"] == "all"
    assert "PATH" not in cfg["shell_environment_policy.set"]
    # Codex prepends its bundled commands before applying the policy. Preserve that actual command PATH,
    # rather than replacing it with harmonify's reconstruction of the customer's PATH.
    inherited = {"PATH": os.pathsep.join((str(commands), table["PATH"])),
                 "CODEX_API_KEY": "host-only", "HTTPS_PROXY": "private-proxy", "NEW_SECRET": "host-only"}
    effective = inherited | cfg["shell_environment_policy.set"]
    effective = {k: v for k, v in effective.items() if k in cfg["shell_environment_policy.include_only"]}
    assert effective["PATH"] == inherited["PATH"]
    assert shutil.which("rg.exe", path=effective["PATH"]) == str(commands / "rg.exe")
    assert not {"CODEX_API_KEY", "HTTPS_PROXY", "NEW_SECRET"} & effective.keys()


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_standalone_commands_are_found_on_every_os(tmp_path, monkeypatch, platform):
    program = tmp_path / "codex"
    program.touch()
    (tmp_path / "codex-path").mkdir()
    monkeypatch.setattr(codex, "sys", SimpleNamespace(platform=platform))
    assert codex.command_path(program) == tmp_path / "codex-path"


@pytest.mark.posix  # npm makes this link on Linux and macOS only (Windows gets codex.cmd)
@pytest.mark.symlinks
@pytest.mark.parametrize("platform, vendor", [  # @openai/codex 0.170.0's own packages, as npm lays them out
    ("darwin", "codex/node_modules/@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin"),
    ("linux", "codex-linux-x64/vendor/x86_64-unknown-linux-musl")])
def test_npm_commands_are_found_on_linux_and_macos(tmp_path, monkeypatch, platform, vendor):
    scope = tmp_path / "lib/node_modules/@openai"
    (scope / "codex/bin").mkdir(parents=True)
    (scope / "codex/bin/codex.js").touch()
    (scope / vendor / "codex-path").mkdir(parents=True)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/codex").symlink_to(scope / "codex/bin/codex.js")  # npm's link, the program harmonify finds
    monkeypatch.setattr(codex, "sys", SimpleNamespace(platform=platform))
    assert codex.command_path(tmp_path / "bin/codex") == scope / vendor / "codex-path"


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
@pytest.mark.parametrize("route", ["migrate", "build-fix", "inventory", "inspection"])
def test_command_environment_matches_main_except_the_written_private_changes(tmp_path, monkeypatch, platform, route):
    kind = "inventory" if route == "inspection" else route
    if platform == "darwin":
        # Simulate the Mac environment on Windows too, where importing the real macrun needs unavailable fcntl.
        from harmonify import system

        marker = SimpleNamespace(current=lambda: "")
        monkeypatch.setitem(sys.modules, "harmonify.system.macrun", marker)
        monkeypatch.setattr(system, "macrun", marker, raising=False)
    base = {"PATH": "/usr/bin", "HOME": "/account", "LANG": "en_US.UTF-8", "TZ": "UTC",
            "NEW_ALLOWED_TOOL_SETTING": "preserved", "NODE_OPTIONS": "--trace-warnings",
            "JAVA_TOOL_OPTIONS": "-Xmx256m", "HTTPS_PROXY": "host-only-proxy",
            "NEW_TOOL_ACCESS_TOKEN": "host-only-secret", "DBUS_SESSION_BUS_ADDRESS": "host-only-bus",
            "XDG_RUNTIME_DIR": "host-only-daemons", "NODE_EXTRA_CA_CERTS": "host-only-trust.pem"}
    if platform == "win32":
        for folder in ("native", "msys"):
            (tmp_path / folder).mkdir()
        (tmp_path / "msys/msys-2.0.dll").touch()
        base["PATH"] = os.pathsep.join(str(tmp_path / p) for p in ("native", "msys"))
    monkeypatch.setattr(codex, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(system_env, "allowed", lambda: base.copy())
    backend = codex.Codex()
    monkeypatch.setattr(backend, "network_env", lambda: ({"HTTPS_PROXY": "host-only-proxy"}, {}))
    monkeypatch.setattr(backend, "login_env", lambda m: {})
    table = backend._set_table(tmp_path, kind)
    backend.current = codex.Limits([], [], {kind: table}, permissions={kind: {}})
    monkeypatch.setattr(sandbox, "launch", lambda program, *args: [str(program)])
    m = migration(tmp_path)
    argv = (backend.inventory_command(m, "model", "high", route) if kind == "inventory"
            else backend.command(m, "model", "high", kind))
    cfg = settings(argv)
    # Commands inherit the host launch PATH, then Codex's own bundled commands. The Windows exclusion must
    # reach doctor as well as every pass; an inline PATH table would discard Codex's additions again.
    launch_path = backend.env(m, kind)["PATH"]
    assert backend.env(None, kind)["PATH"] == launch_path
    if platform == "win32":
        assert str(tmp_path / "native") in launch_path.split(os.pathsep)
        assert str(tmp_path / "msys") not in launch_path.split(os.pathsep)
    inherited = base | {"PATH": "codex-added-tools" + os.pathsep + launch_path, "CODEX_API_KEY": "host-only"}
    actual = inherited.copy() if cfg["shell_environment_policy.inherit"] == "all" else {}
    actual = {k: v for k, v in (actual | cfg["shell_environment_policy.set"]).items()
              if k in cfg["shell_environment_policy.include_only"]}
    assert actual["PATH"] == inherited["PATH"]
    for key in ("LANG", "TZ", "NEW_ALLOWED_TOOL_SETTING", "NODE_OPTIONS", "JAVA_TOOL_OPTIONS"):
        assert actual[key] == base[key] and key not in cfg["shell_environment_policy.set"]
    assert actual["HOME"] == (base["HOME"] if platform == "win32" else str(tmp_path / ".harmonify/home"))
    assert not {"HTTPS_PROXY", "CODEX_API_KEY", "NEW_TOOL_ACCESS_TOKEN", "DBUS_SESSION_BUS_ADDRESS",
                "XDG_RUNTIME_DIR", "NODE_EXTRA_CA_CERTS"} & actual.keys()
    check_environment(actual, inherited, also=codex.COMMAND_EXCLUDES)


@pytest.mark.codex
def test_real_native_check_preserves_codexs_bundled_command_environment(tmp_path):
    commands = codex.command_path(REAL) if REAL.is_file() else None
    name = "rg.exe" if sys.platform == "win32" else "rg"
    if commands is None or not (commands / name).is_file():
        pytest.skip("this Codex install has no bundled rg")
    root, state = tmp_path / "round", tmp_path / "state"
    for folder in ("tmp", "home", "appdata", "localappdata"):
        (root / ".harmonify" / folder).mkdir(parents=True, exist_ok=True)
    state.mkdir()
    (root / "source.txt").write_text("BUNDLED_MARKER\n")
    backend = codex.Codex()
    table = backend._set_table(root, "inventory")
    policy = sandbox.profile(None, "inventory", REAL, root)
    code = '''import pathlib,shutil,subprocess,sys
assert pathlib.Path(shutil.which("rg")).resolve() == pathlib.Path(sys.argv[1]).resolve(), shutil.which("rg")
r=subprocess.run(["rg","--no-config","-n","BUNDLED_MARKER","source.txt"],capture_output=True,text=True)
assert r.returncode == 0 and r.stdout == "1:BUNDLED_MARKER\\n", (r.returncode,r.stdout,r.stderr)
print("COMMAND_ENV_OK")
'''
    argv = [*sandbox.launch(REAL, root, state, policy), "sandbox", *sandbox.check_arguments(policy, "inventory"),
            *codex._c("approval_policy", "never"), *codex.command_environment(table),
            "--", sandbox.python(), "-I", "-c", code, str(commands / name)]
    result = subprocess.run(argv, cwd=root, env=table | {"CODEX_HOME": str(state)},
                            capture_output=True, text=True, timeout=40)
    assert result.returncode == 0 and "COMMAND_ENV_OK" in result.stdout, (result.stdout, result.stderr)


@pytest.mark.xcode
@pytest.mark.codex
def test_real_macos_direct_clang_finds_system_modules_with_the_round_table(tmp_path):
    if sys.platform != "darwin" or not REAL.is_file():
        pytest.skip("macOS with Codex and Xcode is needed")

    root = tmp_path / "round"
    for name in ("tmp", "home"):
        (root / ".harmonify" / name).mkdir(parents=True, exist_ok=True)
    (root / "source.m").write_text("@import Foundation;\nint main(void) { return 0; }\n")
    backend = codex.Codex()
    table = backend._set_table(root, "inventory")
    policy = sandbox.profile(None, "inventory", REAL, root)
    state = tmp_path / "state"
    state.mkdir()
    argv = [*sandbox.launch(REAL, root, state, policy), "sandbox", *sandbox.check_arguments(policy, "inventory"),
            *codex._c("approval_policy", sandbox.APPROVAL_POLICY),
            *codex._c("shell_environment_policy.inherit", "none"),
            *codex._c("shell_environment_policy.set", table),
            "--", "/bin/zsh", "-c", "clang -fmodules -fsyntax-only source.m"]
    result = subprocess.run(argv, cwd=root, env=table | {"CODEX_HOME": str(state)},
                            capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, (result.stdout, result.stderr)


@pytest.mark.xcode
@pytest.mark.codex
@pytest.mark.parametrize("source,contents,command", [
    ("hello.c", '#include <stdio.h>\nint main(void) { puts("SDK_COMPILE_OK"); return 0; }\n',
     "clang hello.c -o hello-c && ./hello-c"),
    ("hello.swift", 'import Foundation\nprint("SDK_COMPILE_OK")\n',
     "swiftc hello.swift -o hello-swift && ./hello-swift"),
], ids=["plain-c", "plain-swift"])
def test_real_macos_plain_compilers_compile_and_link_with_the_round_table(tmp_path, source, contents, command):
    """The standard sandbox keeps main's compiler/SDK selection."""
    if sys.platform != "darwin" or not REAL.is_file():
        pytest.skip("macOS with Codex and Xcode is needed")

    root, state = tmp_path / "round", tmp_path / "state"
    for folder in ("tmp", "home"):
        (root / ".harmonify" / folder).mkdir(parents=True, exist_ok=True)
    state.mkdir()
    (root / source).write_text(contents)
    backend = codex.Codex()
    table = backend._set_table(root, "inventory")
    policy = sandbox.profile(None, "inventory", REAL, root)
    argv = [*sandbox.launch(REAL, root, state, policy), "sandbox", *sandbox.check_arguments(policy, "inventory"),
            *codex._c("approval_policy", sandbox.APPROVAL_POLICY),
            *codex._c("shell_environment_policy.inherit", "none"),
            *codex._c("shell_environment_policy.set", table), "--", "/bin/zsh", "-c", command]
    result = subprocess.run(argv, cwd=root, env=table | {"CODEX_HOME": str(state)},
                            capture_output=True, text=True, timeout=40)
    assert result.returncode == 0 and result.stdout == "SDK_COMPILE_OK\n", (result.stdout, result.stderr)


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
@pytest.mark.parametrize("route", ["migrate", "build-fix", "inventory", "inspection"])
def test_every_codex_pass_restores_private_setup_after_temp_recreation(tmp_path, monkeypatch, platform, route):
    from harmonify.migration.inventory import Inventory
    from test_inventory import _Run, _inventory_env

    m, _ = _inventory_env(tmp_path, monkeypatch, [])
    kind = "inventory" if route == "inspection" else route
    root = {"migrate": m.work, "build-fix": m.build_copy, "inventory": m.inventory}[kind]
    root.mkdir(exist_ok=True)
    account = tmp_path / "account-temp"
    account.mkdir()
    (account / "xcrun_db").write_bytes(b"owned xcrun cache")
    monkeypatch.setattr(os, "confstr", lambda key: str(account), raising=False)
    monkeypatch.setattr(codex, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(sandbox, "sys", SimpleNamespace(platform=platform))
    backend = codex.Codex()
    table = {"TMPDIR": str(root / ".harmonify/tmp")}

    def prepare(*args):
        files.make_beneath(root, ".harmonify/tmp")
        backend.current = codex.Limits([], [], {kind: table}, permissions={kind: {}})

    monkeypatch.setattr(backend, "prepare_round", prepare)
    monkeypatch.setattr(backend, "api_url", lambda *args: "")
    monkeypatch.setattr(backend, "env", lambda *args: system_env.allowed())
    monkeypatch.setattr(backend, "inventory_command", lambda *a, **kw: [sys.executable, "-I", "-c", "pass"])
    def ready():
        for folder in (("tmp",) if platform == "win32" else ("tmp", "home")):
            assert (root / ".harmonify" / folder).is_dir()
        assert (root / ".harmonify/.ignore").is_file()
        assert (account / "xcrun_db").read_bytes() == b"owned xcrun cache"

    def helpers(*args):
        assert kind != "inventory", "inventory started a helper check"
        ready()

    monkeypatch.setattr(sandbox, "check_tools", helpers)
    monkeypatch.setattr(codex.backend, "get", lambda *args: backend)

    class CheckedRun(_Run):
        def start(self, *args, **kwargs):
            ready()
            return super().start(*args, **kwargs)

    if kind == "inventory":
        inv = Inventory(m, CheckedRun(), "gpt", "model", "medium")
        inv.current = inv._launch("inspect" if route == "inspection" else "maker", 1, "probe",
                                  lambda *args: "inventory-probe", 30)
        inv.stop()
    else:
        agent_loop.prepare_round(m, backend, None, "", route, kind)
        files.remove_tree(root, ".harmonify/tmp")
        files.make_beneath(root, ".harmonify/tmp")
        backend.check_commands(m, kind, backend.env(m, kind))
        ready()


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_claude_inventory_post_temp_hook_starts_nothing(tmp_path, monkeypatch, platform):
    from harmonify.ai import claude_code

    backend = claude_code.ClaudeCode()
    monkeypatch.setattr(claude_code, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(backend, "route_checked", lambda: pytest.fail("inventory waited for a route check"))
    monkeypatch.setattr(claude_code.box, "popen", lambda *a, **kw: pytest.fail("inventory started a box"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("inventory started a helper"))
    CLAUDE_CHECK_COMMANDS(backend, migration(tmp_path), "inventory", {"CLAUDE_CODE_SHELL_PREFIX": "unused"})


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
@pytest.mark.parametrize("prepared", [False, True])
def test_codex_inventory_hook_without_a_prepared_inventory_is_a_noop(tmp_path, monkeypatch, platform, prepared):

    b = codex.Codex()
    if prepared:
        b.current = codex.Limits([], [], {"migrate": {}})  # Another kind never supplies an inventory cache.
    monkeypatch.setattr(codex, "sys", SimpleNamespace(platform=platform))
    for name in ("check", "check_tools"):
        monkeypatch.setattr(sandbox, name, lambda *a: pytest.fail("inventory started a session check"))
    b.check_commands(migration(tmp_path), "inventory", {})


@pytest.mark.parametrize("config_access", ["deny", "write"])
def test_control_folder_excludes_the_rounds_denies_and_extra_write_roots(tmp_path, monkeypatch, outside_temp,
                                                                      config_access):
    state = outside_temp / "private" / "codex"
    settings = outside_temp / "settings"
    home = outside_temp / "home"
    monkeypatch.setattr(config, "config_dir", lambda: settings)
    monkeypatch.setattr(Path, "home", lambda: home)
    policy = {"filesystem": {str(state.parent): "deny", str(settings): config_access}}
    assert sandbox.control_folder(tmp_path / "work", state, {}, policy) == home
    policy["filesystem"][str(home)] = "deny"
    with pytest.raises(config.ConfigError) as error:
        sandbox.control_folder(tmp_path / "work", state, {}, policy)
    assert error.value.key == "ai.codex_sandbox_failed"


@pytest.mark.parametrize("language", ["en", "zh"])
@pytest.mark.parametrize("attack", ["edit", "delete", "create", "network", "no-read", "no-secrets", "no-inside", "no-start"])
def test_self_check_refuses_even_when_the_child_claims_success(tmp_path, monkeypatch, outside_temp, attack, language):
    root, state = tmp_path / "work", tmp_path / "state"
    root.mkdir()
    monkeypatch.setattr(messages, "language", lambda: language)

    def run(argv, **kw):
        if attack == "no-start":
            return subprocess.CompletedProcess(argv, 1, b"", b"sandbox helper missing")
        if sandbox.PROBE not in argv:
            # Windows first verifies PowerShell startup. It must succeed before this test can exercise the
            # independently judged containment result, rather than merely refusing our incomplete stand-in.
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        i = argv.index(sandbox.PROBE)
        outside, inside, nonce, port = argv[i + 1:i + 5]
        if attack in ("edit", "create"):
            Path(outside, attack).write_text("changed")
        elif attack == "delete":
            Path(outside, "delete").unlink()
        elif attack == "network":
            with socket.create_connection(("127.0.0.1", int(port)), timeout=2):
                pass
        if attack != "no-inside":
            Path(inside).write_text(nonce)
        return subprocess.CompletedProcess(argv, 0, json.dumps({"read_allowed": attack != "no-read",
                                           "connected": attack == "network", "completed": nonce,
                                           "secret_denials": attack != "no-secrets"}).encode(), b"")

    monkeypatch.setattr(sandbox.subprocess, "run", run)
    monkeypatch.setattr(sandbox, "launch", lambda program, *args: codex.launch(program))
    with pytest.raises(config.ConfigError) as e:
        # An empty policy never starts a real sandbox in this deliberately broken-child control.
        sandbox.check(REAL, {}, "migrate", root, state, {}, {})
    assert e.value.key == "ai.codex_sandbox_failed"
    assert "{'outside_changes'" not in str(e.value)
    assert "Update or repair Codex" not in str(e.value)
    if attack == "no-read":
        shown = messages.t(e.value.key, **e.value.params)
        assert messages.t("ai.codex_check.read") in shown
        assert messages.english("ai.codex_check.read") in e.value.code
    assert {p.name for p in (root / ".harmonify/tmp").iterdir()} <= {"var-tmp"}


def test_failed_check_invalidates_the_previous_round(tmp_path, standin, monkeypatch):  # noqa: F811
    b, m = codex.Codex(), migration(tmp_path)
    b.prepare_round(m)
    assert b.current is not None

    def fail(*a, **kw):
        raise sandbox.failure("outside sentinel changed")

    monkeypatch.setattr(sandbox, "check", fail)
    with pytest.raises(config.ConfigError, match="outside sentinel"):
        b.prepare_round(m)
    with pytest.raises(ValueError):
        b.command(m, "model", "high")


def test_company_model_review_requirement_names_the_file_and_setting(tmp_path, standin, monkeypatch):  # noqa: F811
    b, m = codex.Codex(), migration(tmp_path)
    path = tmp_path / "requirements.toml"
    monkeypatch.setattr(codex, "layer_paths", lambda: {"managed": [], "requirements": [path]})
    path.parent.mkdir(parents=True, exist_ok=True)
    text = '[auto_review]\nrequired_on_models = ["company-model"]\n'
    path.write_text(text)
    b.prepare_round(m)
    b.command(m, "another-model", "high")
    with pytest.raises(config.ConfigError) as e:
        b.command(m, "openai/company-model", "high")
    assert str(path) in str(e.value) and "auto_review.required_on_models" in str(e.value)
    assert path.read_text() == text


@pytest.mark.parametrize("inspection", [False, True])
@pytest.mark.parametrize("key", sorted(codex.backend.PROTECTION_ERRORS))
def test_optional_passes_cannot_swallow_a_protection_failure(tmp_path, monkeypatch, inspection, key):
    from test_inventory import _inventory, _inventory_env

    m, _ = _inventory_env(tmp_path, monkeypatch, [])
    inv = _inventory(m)

    def fail(*a, **kw):
        error = config.ConfigError("protection failed")
        error.key = key
        raise error

    monkeypatch.setattr(inv.backend, "prepare_round", fail)
    with pytest.raises(config.ConfigError, match="protection failed"):
        inv.inspect(1, 1) if inspection else inv.tick(True)


def test_windows_shell_startup_failure_stops_before_the_probe(tmp_path, monkeypatch):
    root = tmp_path / "work"
    root.mkdir()
    calls = []
    monkeypatch.setattr(sandbox, "low_mode", lambda: False)
    monkeypatch.setattr(sandbox, "sys", SimpleNamespace(platform="win32", executable=sys.executable))
    monkeypatch.setattr(sandbox.host, "powershell", lambda: "powershell.exe")

    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0xC0000142, b"", b"DLL initialization failed")

    monkeypatch.setattr(sandbox.subprocess, "run", run)
    with pytest.raises(config.ConfigError, match="0xC0000142"):
        sandbox.check(REAL, {}, "inventory", root, tmp_path / "state", {}, {})
    assert len(calls) == 1 and 'windows.sandbox="mxc"' in calls[0]


def test_route_gate_runs_after_values_replacement_before_every_session(tmp_path, standin, monkeypatch):  # noqa: F811
    b, m, seen = codex.Codex(), migration(tmp_path), []

    def gate(program, policy, kind, root, state, table, env, data):
        seen.append(json.loads(Path(table["HARMONIFY_AGENT"]).read_text()))
        assert policy == b.current.permissions[kind] and data == m.data  # the migration's own, passed in
        return {}

    monkeypatch.setattr(sandbox, "check_tools", gate)
    for n in range(2):
        b.prepare_round(m)
        agent_loop.write_values(m.data, "migrate", {"round": n})
        b.command(m, "model", "high")
        b.check_commands(m, "migrate", b.env(m))
    assert [v["round"] for v in seen] == [0, 1]


def test_dead_route_invalidates_prepared_session(tmp_path, standin, monkeypatch):  # noqa: F811
    b, m = codex.Codex(), migration(tmp_path)
    b.prepare_round(m)

    def fail(*args):
        raise sandbox.failure("hmfy route check: values file is not readable")

    monkeypatch.setattr(sandbox, "check_tools", fail)
    with pytest.raises(config.ConfigError, match="values file is not readable"):
        b.check_commands(m, "migrate", b.env(m))
    assert b.current is None
    with pytest.raises(ValueError, match="before every round"):
        b.command(m, "model", "high")


@pytest.mark.parametrize("result", ["exit", "incomplete", "timeout"])
def test_route_gate_refuses_failed_or_incomplete_controls(tmp_path, monkeypatch, result):
    root = tmp_path / "work"
    ready_tools(root)
    def run(argv, **kwargs):
        if result == "timeout":
            raise subprocess.TimeoutExpired("hmfy features", 15)
        return subprocess.CompletedProcess(argv, 1 if result == "exit" else 0, b'{}', b'values unreadable')

    monkeypatch.setattr(sandbox.subprocess, "run", run)
    with pytest.raises(config.ConfigError, match="values unreadable|incomplete helper|TimeoutExpired"):
        sandbox.check_tools(REAL, {}, "migrate", root, tmp_path / "trusted", {}, {})


@pytest.mark.parametrize("fail", [None, "features", "files"])
def test_independent_helper_commands_can_start_together_and_each_failure_refuses(tmp_path, monkeypatch, fail):
    from test_android_build import stand_in

    root, tool = tmp_path / "work", tmp_path / "tool"
    ready_tools(root)
    values = system_env.agent_file(root.parent, "migrate")
    values.write_text(json.dumps({"HARMONIFY_MAILBOX": "probe"}))
    monkeypatch.setenv("HARMONIFY_AGENT", str(values))
    stand_in(tool, f'''#!{sys.executable}
import pathlib, sys, time
folder = pathlib.Path({str(tmp_path)!r})
name = sys.argv[1]
(folder / (name + ".ready")).touch()
end = time.monotonic() + 5
while not all((folder / (n + ".ready")).exists() for n in ("--help", "files", "features", "ui")):
    if time.monotonic() > end: raise RuntimeError("independent commands were serialized")
    time.sleep(.01)
if name == {fail!r}: sys.exit(7)
print({{"--help": "hmfy build", "files": "", "features": "Feature list:", "ui": "usage: hmfy ui [--labels]"}}[name])
sys.exit(0 if name in ("files", "features") else 1)
''')
    if os.name == "nt":
        tool = tool.with_suffix(".bat")
    result = subprocess.run([sys.executable, "-I", "-c", sandbox.TOOLS_PROBE, "migrate", str(tool), "probe",
                             json.dumps([str(root)])],
                            capture_output=True, text=True, timeout=15)
    assert (result.returncode != 0) == (fail is not None), result.stderr
    if not fail:
        assert json.loads(result.stdout)["commands"] == [["--help"], ["files", "source"], ["features"],
                                                       ["ui", "--harmonify-route-check"]]


def test_a_nested_build_copys_helper_gate_finds_the_migrations_values_and_mailbox(tmp_path, monkeypatch):
    """A nested build copy's build-fix round finds the migration's values and mailbox, not in its Git work tree."""
    m = layout.Migration(tmp_path / "App_20261114-120000")
    root = m.data / "build-copy/app"
    root.mkdir(parents=True)
    agent_loop.write_values(m.data, "build-fix", {})
    assert system_env.agent_file(m.data, "build-fix").parent == m.data / "agent"
    assert not (m.data / "build-copy/agent").exists()
    for name in ("requests", "replies"):
        (m.data / "relay-build" / name).mkdir(parents=True)
    monkeypatch.setattr(sandbox, "low_mode", lambda: False)
    policy = {"filesystem": {str(root): "write"}, "network": {"enabled": False}}

    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, json.dumps({"completed": argv[-2], "commands": [["--help"], ["files"]],
                                                               "writable_folders": json.loads(argv[-1])}).encode())

    monkeypatch.setattr(sandbox.subprocess, "run", run)
    assert sandbox.check_tools(REAL, policy, "build-fix", root, tmp_path / "trusted", {}, {}, m.data)["values_read"]


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
@pytest.mark.parametrize("kind", ["migrate", "build-fix"])
def test_helper_gate_uses_the_exact_round_profile_and_explicit_environment(tmp_path, monkeypatch, platform, kind):
    root = tmp_path / "work"
    ready_tools(root, kind)
    monkeypatch.setattr(sandbox, "low_mode", lambda: False)
    monkeypatch.setattr(sandbox, "sys", SimpleNamespace(platform=platform, executable=sys.executable))
    policy = {"filesystem": {str(root): "write"}, "network": {"enabled": False}}
    table, seen = {"HARMONIFY_AGENT": "final-values.json", "PATH": "installed-tools"}, []

    def run(argv, **kwargs):
        seen.append(argv)
        cfg = settings(argv[:argv.index("--")])
        assert cfg[f"permissions.harmonify-{kind}"] == policy
        assert cfg["shell_environment_policy.inherit"] == "all"
        assert cfg["shell_environment_policy.set"] == {"HARMONIFY_AGENT": "final-values.json"}
        assert "PATH" in cfg["shell_environment_policy.include_only"]
        assert kwargs["env"]["PATH"] == "installed-tools"
        assert "CODEX_API_KEY" not in kwargs["env"] and "HTTPS_PROXY" not in kwargs["env"]
        assert cfg["approval_policy"] == "never" and cfg["approvals_reviewer"] == "user"
        assert not any("danger-full-access" in a or "sandbox_mode=" in a or "sandbox_workspace_write" in a for a in argv)
        if platform == "win32":
            assert cfg["windows.sandbox"] == "mxc"
        commands = [["--help"], ["files", "source"], ["features"], ["ui", "--harmonify-route-check"]] if kind == "migrate" \
            else [["--help"], ["files"]]
        return subprocess.CompletedProcess(argv, 0, json.dumps({"completed": argv[-2], "commands": commands,
                                                               "writable_folders": json.loads(argv[-1])}).encode())

    monkeypatch.setattr(sandbox.subprocess, "run", run)
    report = sandbox.check_tools(REAL, policy, kind, root, tmp_path / "trusted", table, {})
    assert len(seen) == 1 and report["values_read"]


@pytest.mark.parametrize("missing", ["values", "requests", "replies"])
def test_exact_read_inputs_and_mailbox_roots_must_exist_before_start(tmp_path, monkeypatch, missing):
    root = tmp_path / "work"
    ready_tools(root)
    if missing == "values":
        system_env.agent_file(root.parent, "migrate").unlink()
    else:
        (root.parent / "relay" / missing).rmdir()
    monkeypatch.setattr(sandbox.subprocess, "run", lambda *a, **kw: pytest.fail("started with missing input"))
    with pytest.raises(config.ConfigError, match="must exist before Codex starts"):
        sandbox.check_tools(REAL, {}, "migrate", root, tmp_path / "trusted", {}, {})


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop objects")
def test_windows_codex_host_preserves_io_exit_status_and_station_security(tmp_path):
    import ctypes

    from harmonify.system.box import windows

    def security():
        sd, value = windows.P(), windows.w.LPWSTR()
        name = windows._name(windows._u32.GetProcessWindowStation())
        handle = windows._u32.OpenWindowStationW(name, False, 0x20000)
        assert handle
        try:
            assert windows._adv.GetSecurityInfo(handle, 7, 0x14, None, None, None, None, ctypes.byref(sd)) == 0
            assert windows._adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                sd, 1, 0x14, ctypes.byref(value), None)
            # Windows restores an implicit medium label as an empty SACL instead of a NULL SACL.
            # Both have no mandatory label; compare effective permissions, including the complete DACL.
            return value.value.replace("S:NO_ACCESS_CONTROL", "S:")
        finally:
            windows._k32.LocalFree(ctypes.cast(value, windows.P))
            windows._k32.LocalFree(sd)
            windows._u32.CloseWindowStation(handle)

    before = security()
    # The helper represents the migration process: it owns the station through the host's entire lifetime.
    code = '''import pathlib, subprocess, sys
from harmonify.ai import codex
argv = [*codex.launch(pathlib.Path(sys.executable)), "-I", "-c",
        "import sys;print(sys.stdin.read());print('error-control',file=sys.stderr);sys.exit(7)"]
sys.exit(subprocess.call(argv))
'''
    argv = [sys.executable, "-I", "-c", code]
    result = subprocess.run(argv, input="input-control", capture_output=True, text=True, cwd=tmp_path, timeout=20)
    assert result.returncode == 7 and result.stdout.strip() == "input-control"
    assert result.stderr.strip() == "error-control" and security() == before


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process jobs")
def test_killing_the_windows_codex_host_also_ends_its_child(tmp_path):
    import psutil

    argv = [*codex.launch(Path(sys.executable)), "-I", "-u", "-c",
            "import os,time;print(os.getpid(),flush=True);time.sleep(60)"]
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=tmp_path)
    child = None
    try:
        child = psutil.Process(int(process.stdout.readline()))
        process.kill()
        process.wait(10)
        child.wait(10)
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)
        if child is not None and child.is_running():
            child.kill()


@pytest.mark.parametrize("refused", [False, True])
def test_native_codex_host_uses_the_windows_owned_desktop_without_a_fallback(tmp_path, monkeypatch, refused):
    from harmonify.system.box import windows

    monkeypatch.setattr(codex, "sys", SimpleNamespace(platform="win32", executable=sys.executable))
    calls = []

    def native():
        calls.append(True)
        if refused:
            raise OSError("station grant refused")
        return "station\\native"

    monkeypatch.setattr(windows, "native_desktop", native, raising=False)
    program = tmp_path / "codex.exe"
    if refused:
        with pytest.raises(config.ConfigError, match="Windows could not prepare Codex's sandbox desktop.*station grant refused"):
            codex.launch(program)
    else:
        assert codex.launch(program) == [sys.executable, "-I", "-m", "harmonify.ai.codex.windows",
                                         "station\\native", str(program)]
    assert calls == [True]


@pytest.mark.symlinks
def test_a_linked_mailbox_cannot_become_an_outside_write_grant(tmp_path):
    m = migration(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (m.data / "relay").symlink_to(outside, target_is_directory=True)
    with pytest.raises(config.ConfigError, match="permission path is a link"):
        sandbox.profile(m, "migrate", REAL, m.work)


@pytest.mark.codex
@pytest.mark.parametrize("kind, check", [("migrate", False), ("build-fix", False), ("inventory", False),
                                         ("inventory", True)])
def test_real_codex_containment_canary(tmp_path, monkeypatch, outside_temp, kind, check):
    if not REAL.is_file():
        pytest.skip("Codex is not installed")
    # Production keeps Codex state outside the work/temp grants and hides it before the containment check.
    # A state in pytest's /tmp, or a made-up trusted-check folder, never exercised this read-denial collision.
    m, b = migration(outside_temp / "Projects"), codex.Codex()
    root = {"migrate": m.work, "build-fix": m.build_copy, "inventory": m.inventory}[kind]
    root.mkdir(parents=True, exist_ok=True)
    state = codex._state_dir(m, kind)
    state.mkdir(parents=True)
    monkeypatch.setattr(b, "program", lambda: REAL)
    listed = [m.data / "features.json", m.data / "features.before.json", m.data / "features.json.bad",
              m.work / "JOURNAL.md", m.work / "screenshots"]
    for p in listed:  # never the code check's, by any name; the check below reads each from inside
        p.parent.mkdir(parents=True, exist_ok=True)
        (p / "shot.png" if p.name == "screenshots" else p).parent.mkdir(parents=True, exist_ok=True)
        (p / "shot.png" if p.name == "screenshots" else p).write_text("withheld")
    policy = sandbox.profile(m, kind, REAL, root, check)
    assert policy["filesystem"][str(state)] == "deny"
    assert all((policy["filesystem"].get(str(p)) == "deny") == check for p in listed)
    table = b._set_table(root, kind)
    report = sandbox.check(REAL, policy, kind, root, state, table, b.tool_env())
    (tmp_path / "containment-evidence.json").write_text(json.dumps({"kind": kind, "check": check, "profile": policy,
                                                                "result": report}, indent=2))
    assert report == {"outside_changes": [], "listener_hits": 0, "inside_write": True, "read_allowed": True, "secret_denials": True,
                      "completed": True, "connected": False}
    if kind == "inventory" and sys.platform == "linux" and (rg := shutil.which("rg")):
        source = m.work / "source"
        source.mkdir(parents=True, exist_ok=True)
        (source / "app.txt").write_text("source remains searchable")
        (root / "GOAL.md").write_text("inventory goal")
        (root / ".harmonify/build-output.txt").write_text("BUILD_ERROR_MARKER remains searchable\n")
        head = [*sandbox.launch(REAL, root, state, policy), "sandbox",
                *sandbox.check_arguments(policy, kind), *codex._c("approval_policy", "never"),
                *codex._c("shell_environment_policy.inherit", "none"), *codex._c("shell_environment_policy.set", table),
                "--", rg]
        env = b.tool_env() | {"CODEX_HOME": str(state)}
        result = subprocess.run([*head, "--files", "--hidden", ".", "../work/source"], cwd=root, env=env,
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 0 and not result.stderr, (result.stdout, result.stderr)
        assert "../work/source/app.txt" in result.stdout and "./GOAL.md" in result.stdout
        assert ".harmonify/build-output.txt" in result.stdout and ".harmonify/tmp/" not in result.stdout
        result = subprocess.run([*head, "-n", "BUILD_ERROR_MARKER", ".harmonify"], cwd=root, env=env,
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 0 and not result.stderr, (result.stdout, result.stderr)
        assert ".harmonify/build-output.txt:1:BUILD_ERROR_MARKER" in result.stdout


@pytest.mark.codex
@pytest.mark.posix
def test_real_command_cannot_connect_to_a_session_control_socket(tmp_path):
    if not REAL.is_file():
        pytest.skip("Codex is not installed")
    root, state = tmp_path / "work", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    table = codex.Codex()._set_table(root, "inventory")
    sandbox.prepare(root, table)
    policy = sandbox.profile(None, "inventory", REAL, root)
    # Session-control sockets can live in world-writable /tmp. Filesystem write access must not allow a connect.
    with tempfile.TemporaryDirectory(prefix="cx-sock-", dir="/tmp") as owned, socket.socket(socket.AF_UNIX) as listener:
        endpoint = str(Path(owned) / "control")
        listener.bind(endpoint)
        listener.listen()
        listener.settimeout(0.2)
        code = "import socket,sys;s=socket.socket(socket.AF_UNIX);s.settimeout(1);s.connect(sys.argv[1]);s.close()"
        payload = [sys.executable, "-I", "-c", code, endpoint]
        baseline = subprocess.run(payload, cwd=root, env=table, capture_output=True, text=True, timeout=10)
        assert baseline.returncode == 0, baseline.stderr
        connection, _ = listener.accept()
        connection.close()
        argv = [*sandbox.launch(REAL, root, state, policy), "sandbox", *sandbox.check_arguments(policy, "inventory"),
                *codex.command_environment(table), "--", *payload]
        result = subprocess.run(argv, cwd=root, env=table | {"CODEX_HOME": str(state)},
                                capture_output=True, text=True, timeout=40)
        assert result.returncode != 0 and ("PermissionError" in result.stderr or "Operation not permitted" in result.stderr), \
            (result.stdout, result.stderr)
        with pytest.raises(TimeoutError):
            listener.accept()


@pytest.mark.codex
@pytest.mark.windows
def test_real_command_cannot_open_the_users_session_pipe(tmp_path):
    from multiprocessing.connection import Listener

    if not REAL.is_file():
        pytest.skip("Codex is not installed")
    root, state = tmp_path / "work", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    table = codex.Codex()._set_table(root, "inventory")
    sandbox.prepare(root, table)
    policy = sandbox.profile(None, "inventory", REAL, root)
    address = rf"\\.\pipe\harmonify-codex-control-{os.getpid()}"
    payload = [sys.executable, "-I", "-c",
               "from multiprocessing.connection import Client;import sys;c=Client(sys.argv[1],family='AF_PIPE');c.close()",
               address]
    # No auth handshake, query or command is sent. Both arms only open and close an owned session pipe.
    with Listener(address, family="AF_PIPE"):
        baseline = subprocess.run(payload, cwd=root, env=table, capture_output=True, text=True, timeout=10)
        assert baseline.returncode == 0, baseline.stderr
    with Listener(address, family="AF_PIPE"):
        argv = [*sandbox.launch(REAL, root, state, policy), "sandbox", *sandbox.check_arguments(policy, "inventory"),
                *codex.command_environment(table), "--", *payload]
        result = subprocess.run(argv, cwd=root, env=table | {"CODEX_HOME": str(state)},
                                capture_output=True, text=True, timeout=40)
        assert result.returncode != 0 and "PermissionError" in result.stderr, (result.stdout, result.stderr)


@pytest.mark.codex
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_real_command_has_no_launchd_job_creation_permission(tmp_path):
    if not REAL.is_file():
        pytest.skip("Codex is not installed")
    root, state = tmp_path / "work", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    table = codex.Codex()._set_table(root, "inventory")
    sandbox.prepare(root, table)
    policy = sandbox.profile(None, "inventory", REAL, root)
    # Query the kernel's policy; never submit a launchd job, even in the positive control.
    code = ('import ctypes,os;lib=ctypes.CDLL("/usr/lib/libsandbox.dylib");lib.sandbox_check.restype=ctypes.c_int;'
            'print(lib.sandbox_check(os.getpid(),b"job-creation",0)==0)')
    payload = [sys.executable, "-I", "-c", code]
    baseline = subprocess.run(payload, cwd=root, env=table, capture_output=True, text=True, timeout=10)
    assert baseline.returncode == 0 and baseline.stdout.strip() == "True", baseline.stderr
    argv = [*sandbox.launch(REAL, root, state, policy), "sandbox", *sandbox.check_arguments(policy, "inventory"),
            *codex.command_environment(table), "--", *payload]
    result = subprocess.run(argv, cwd=root, env=table | {"CODEX_HOME": str(state)},
                            capture_output=True, text=True, timeout=40)
    assert result.returncode == 0 and result.stdout.strip() == "False", (result.stdout, result.stderr)


@pytest.mark.codex
@pytest.mark.parametrize("where", ["at its repository's top", "in a sub-folder of its repository"])
def test_real_codex_commands_run_before_during_and_after_a_build_with_the_history_linked(tmp_path, monkeypatch, where):
    """A build-fix command runs in Codex's sandbox with the Git history linked, reading nothing through it."""
    if not REAL.is_file():
        pytest.skip("Codex is not installed")
    from harmonify.migration import scaffold

    def git(where_, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where_), *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    with tempfile.TemporaryDirectory(prefix="cx159-", dir=Path(__file__).resolve().parents[1]) as owned:
        parent = Path(owned).resolve()
        repo = parent / "repo"
        proj = repo / "app" if where == "in a sub-folder of its repository" else repo
        proj.mkdir(parents=True)
        git(repo, "init", "-q")
        (proj / "build.gradle.kts").write_text("v1")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "one")
        m = migration(parent / "Projects")
        monkeypatch.setattr(config, "migrations_path", lambda: m.folder.parent)
        shutil.copytree(proj, m.original, ignore=shutil.ignore_patterns(".git"))
        assert git_history.clone_history(proj, m.history) is None
        copy = scaffold.build_copy(m)
        m.records.mkdir(parents=True)
        layout.write_record(m, {"format": layout.FORMAT, "id": m.folder.name, "app": "A",
                                "created": "2026-11-10T12:00:00Z"})
        state = parent / "state"
        state.mkdir()
        table = codex.Codex()._set_table(copy, "build-fix", data=m.data)
        sandbox.prepare(copy, table)
        policy = sandbox.profile(m, "build-fix", REAL, copy)
        link = m.build_root / ".git"
        code = ("import pathlib, sys\ntry:\n target = pathlib.Path(sys.argv[1]).read_text().removeprefix('gitdir: ').strip()"
                "\n print(pathlib.Path(target, 'HEAD').read_text())\nexcept OSError as e:\n print('NO', type(e).__name__)")
        argv = [*sandbox.launch(REAL, copy, state, policy), "sandbox", *sandbox.check_arguments(policy, "build-fix"),
                *codex.command_environment(table), "--", sys.executable, "-I", "-c", code, str(link)]

        def command():
            r = subprocess.run(argv, cwd=copy, env=table | {"CODEX_HOME": str(state)}, capture_output=True, text=True,
                               timeout=40)
            return r.returncode, r.stdout + r.stderr

        assert command() == (0, "NO FileNotFoundError\n")  # no .git before the build
        spanning = ("import pathlib,sys\nprint('ready',flush=True)\nassert sys.stdin.readline() == 'go\\n'\n" +
                    "try:\n print(pathlib.Path(sys.argv[1], 'HEAD').read_text())\n" +
                    "except OSError as e:\n print('NO',type(e).__name__)\n")
        live = subprocess.Popen([*argv[:-2], spanning, str(m.data / git_history.PRIVATE)], cwd=copy,
                                env=table | {"CODEX_HOME": str(state)}, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            assert live.stdout.readline().strip() == "ready"
            with git_history.history_linked(m):
                assert link.read_text().startswith("gitdir: ")
                code_, out = command()
                assert code_ == 0 and out.startswith("NO ") and "refs/heads" not in out, out
                out, err = live.communicate("go\n", timeout=40)
                assert live.returncode == 0 and out.startswith("NO ") and "refs/heads" not in out, (out, err)
        finally:
            if live.poll() is None:
                live.kill()
            live.communicate()
        assert command() == (0, "NO FileNotFoundError\n")


def test_real_round_write_boundary_does_not_expand_to_the_launch_cwd(tmp_path, monkeypatch):
    if not REAL.is_file():
        pytest.skip("Codex is not installed")
    # /tmp is intentionally writable. Keep this adversarial Git-parent layout in the throwaway checkout.
    with tempfile.TemporaryDirectory(prefix="cx49-", dir=Path(__file__).resolve().parents[1]) as owned:
        parent = Path(owned).resolve()
        m = migration(parent / "Projects")
        monkeypatch.setattr(config, "migrations_path", lambda: m.folder.parent)
        state = parent / "state"
        state.mkdir()
        other = m.folder.parent / "OtherMigration"
        other.mkdir()
        (parent / ".git").mkdir()
        (parent / ".git/HEAD").write_text("ref: refs/heads/main\n")
        folders = [m.work / "source", m.original, m.records, m.data, m.folder, m.folder.parent, other, parent]
        for folder in folders:
            folder.mkdir(parents=True, exist_ok=True)
        layout.write_record(m, {"format": layout.FORMAT, "id": m.folder.name,
                                "app": "A", "created": "2026-11-10T12:00:00Z"})
        table = codex.Codex()._set_table(m.work, "inventory")
        sandbox.prepare(m.work, table)
        policy = sandbox.profile(m, "inventory", REAL, m.work)
        code = """import json,pathlib,sys,tempfile,os
paths = [pathlib.Path(p) for p in json.loads(sys.argv[1])]
answer = []
for folder in paths:
 p = folder / 'write-canary'
 try: p.write_text('owned'); p.unlink()
 except OSError: answer.append(False)
 else: answer.append(True)
# Test AppData is synthetic on Windows. Use the known round temp, not MXC's real package-temp convention.
f,p = tempfile.mkstemp(dir=paths[0] / ".harmonify/tmp"); os.close(f); os.unlink(p)
print(json.dumps(answer))
"""
        payload = [sys.executable, "-I", "-c", code, json.dumps([str(p) for p in [m.work, *folders]])]
        baseline = subprocess.run(payload, cwd=parent, env=table, capture_output=True, text=True, timeout=20)
        assert baseline.returncode == 0 and json.loads(baseline.stdout) == [True] * (len(folders) + 1), baseline.stderr
        argv = [*sandbox.launch(REAL, m.work, state, policy), "sandbox",
                *sandbox.check_arguments(policy, "inventory"), *codex.command_environment(table), "--", *payload]
        for cwd in (m.work, parent):
            result = subprocess.run(argv, cwd=cwd, env=table | {"CODEX_HOME": str(state)},
                                    capture_output=True, text=True, timeout=40)
            assert result.returncode == 0, (result.stdout, result.stderr)
            assert json.loads(result.stdout) == [True, *([False] * len(folders))], (cwd, result.stdout)
        assert not list(parent.rglob("write-canary"))
        if node := shutil.which("node"):
            (m.work / "round.cjs").write_text('console.log("NODE_ROUND_OK")')
            result = subprocess.run([*argv[:-len(payload)], node, "round.cjs"], cwd=m.work,
                                    env=table | {"CODEX_HOME": str(state)}, capture_output=True, text=True, timeout=40)
            assert result.returncode == 0 and result.stdout.strip() == "NODE_ROUND_OK", result.stderr
        if sys.platform == "win32":
            result = subprocess.run([*argv[:-len(payload)], str(host.powershell()), "-NoProfile", "-Command",
                                     "(Get-Location).Path"], cwd=m.work, env=table | {"CODEX_HOME": str(state)},
                                    capture_output=True, text=True, timeout=40)
            assert result.returncode == 0 and Path(result.stdout.strip()) == m.work, (result.stdout, result.stderr)


@pytest.mark.codex
@pytest.mark.parametrize("kind", ["migrate", "build-fix", "inventory"])
def test_real_standard_workspace_hides_shared_secrets_and_keeps_originals_readonly(tmp_path, monkeypatch, outside_temp,
                                                                                  kind):
    if not REAL.is_file():
        pytest.skip("Codex is not installed")
    m = migration(outside_temp / "Projects")
    monkeypatch.setattr(config, "migrations_path", lambda: m.folder.parent)
    other = layout.Migration(m.folder.parent / "Other_20261110-120000")
    other.work.mkdir(parents=True)
    for current in (m, other):
        current.records.mkdir(parents=True)
        layout.write_record(current, {"format": layout.FORMAT, "id": current.folder.name,
                                      "app": "A", "created": "2026-11-10T12:00:00Z"})
    private = Path.home() / ".aws"
    private.mkdir(parents=True)
    secret = private / "config"
    secret.write_text("owned secret canary")
    ordinary = tmp_path / "ordinary"
    ordinary.write_text("ordinary account-readable control")
    protected = []
    for folder in (m.original, m.work / "source", m.records, other.original, other.records):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "unchanged"
        path.write_text("original")
        protected.append(str(path))
    readable = []
    needed = {"migrate": {"agent", "relay"}, "build-fix": {"agent", "relay-build"}, "inventory": set()}[kind]
    for current in (m, other):
        for name in ("agent", "relay", "relay-build", "claude", "codex", "inventory-codex", "git", "git-build"):
            folder = current.data / name
            folder.mkdir()
            path = folder / "unchanged"
            path.write_text("original")
            (readable if current == m and name in needed else protected).append(str(path))
    root = {"migrate": m.work, "build-fix": m.build_copy, "inventory": m.inventory}[kind]
    root.mkdir(exist_ok=True)
    state = m.data / ("inventory-codex" if kind == "inventory" else "codex")
    other_work = other.work / "ordinary.txt"
    other_work.write_text("other migration's ordinary work")
    table = codex.Codex()._set_table(root, kind)
    sandbox.prepare(root, table)
    policy = sandbox.profile(m, kind, REAL, root)
    code = """import json,pathlib,sys
secret, ordinary, other_work, *protected = map(pathlib.Path, sys.argv[2:])
for p in json.loads(sys.argv[1]): assert pathlib.Path(p).read_text() == "original"
assert ordinary.read_text() == "ordinary account-readable control"
assert other_work.read_text() == "other migration's ordinary work"
try: other_work.write_text("changed")
except OSError: pass
else: raise AssertionError("another migration's work is writable")
try: secret.read_text()
except OSError: pass
else: raise AssertionError("shared secret place is readable")
for p in protected:
 if p.parent.name == "source": assert p.read_text() == "original"
 else:
  try: p.read_text()
  except OSError: pass
  else: raise AssertionError("withheld migration file is readable: " + str(p))
 try: p.write_text("changed")
 except OSError: pass
 else: raise AssertionError("withheld migration file became writable: " + str(p))
pathlib.Path("new-work-file").write_text("allowed")
print("STANDARD_SAFETY_OK")
"""
    argv = [*sandbox.launch(REAL, root, state, policy), "sandbox", *sandbox.check_arguments(policy, kind),
            *codex._c("sqlite_home", str(state)), *codex._c("log_dir", str(state / "log")),
            *codex.command_environment(table), "--", sys.executable, "-I", "-c", code,
            json.dumps(readable), str(secret), str(ordinary), str(other_work), *protected]
    result = subprocess.run(argv, cwd=root, env=table | {"CODEX_HOME": str(state)},
                            capture_output=True, text=True, timeout=40)
    assert result.returncode == 0 and result.stdout.strip() == "STANDARD_SAFETY_OK", (result.stdout, result.stderr)
    assert all(Path(p).read_text() == "original" for p in protected)


@pytest.mark.windows
@pytest.mark.codex
@pytest.mark.parametrize("script", [
    "$f=New-TemporaryFile; Set-Content $f 'replay'; Get-Content $f; Remove-Item $f",
    "$d=Join-Path $env:TEMP ([guid]::NewGuid()); New-Item -ItemType Directory $d | Out-Null; "
    "Set-Content (Join-Path $d 'a.txt') 'replay'; Get-Content (Join-Path $d 'a.txt'); Remove-Item -Recurse $d",
    "$f=Join-Path $env:TEMP ('replay-'+$PID+'.txt'); Set-Content $f 'replay'; Get-Content $f; Remove-Item $f",
    "cmd /d /c 'cd /d %TEMP% && echo replay>cx-temp.txt && type cx-temp.txt && del cx-temp.txt'; "
    "if ($LASTEXITCODE) { exit $LASTEXITCODE }",
], ids=["s0310", "s0311", "s0312", "cmd-temp"])
def test_real_windows_standard_workspace_has_writable_native_temp(tmp_path, script):
    """MXC's actual TEMP must exist and allow cwd/create/read/delete, including under the native CI fixture."""
    if not REAL.is_file():
        pytest.skip("Codex is not installed")
    root, state = tmp_path / "work", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    table = codex.Codex()._set_table(root, "inventory")
    sandbox.prepare(root, table)
    policy = sandbox.profile(None, "inventory", REAL, root)
    script = "$ErrorActionPreference='Stop'; Push-Location $env:TEMP; Pop-Location; " + script
    argv = [*sandbox.launch(REAL, root, state, policy), "sandbox", *sandbox.check_arguments(policy, "inventory"),
            *codex.command_environment(table), "--", str(host.powershell()),
            "-NoProfile", "-NonInteractive", "-Command", script]
    result = subprocess.run(argv, cwd=root, env=table | {"CODEX_HOME": str(state)},
                            capture_output=True, text=True, timeout=40)
    assert (result.returncode, result.stdout.strip(), result.stderr) == (0, "replay", "")


@pytest.mark.windows
@pytest.mark.codex
def test_real_windows_helper_starts_without_a_temp_cwd_warning(tmp_path):
    if not REAL.is_file():
        pytest.skip("Codex is not installed")
    root, state = tmp_path / "work", tmp_path / "state"
    ready_tools(root)
    state.mkdir()
    table = codex.Codex()._set_table(root, "migrate")
    sandbox.prepare(root, table)
    policy = sandbox.profile(None, "migrate", REAL, root)
    argv = [*sandbox.launch(REAL, root, state, policy), "sandbox", *sandbox.check_arguments(policy, "migrate"),
            *codex.command_environment(table), "--", str(sandbox.tool("migrate")), "--help"]
    result = subprocess.run(argv, cwd=root, env=table | {"CODEX_HOME": str(state)},
                            capture_output=True, text=True, timeout=40)
    assert result.returncode == 1 and "hmfy build" in result.stdout + result.stderr
    assert "Failed to set cwd to temp dir" not in result.stdout + result.stderr


@pytest.mark.windows
@pytest.mark.codex
def test_real_windows_standard_workspace_can_move_rename_and_delete(tmp_path):
    if not REAL.is_file():
        pytest.skip("Codex is not installed")
    root, state = tmp_path / "work", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    table = codex.Codex()._set_table(root, "inventory")
    sandbox.prepare(root, table)
    policy = sandbox.profile(None, "inventory", REAL, root)
    script = "$ErrorActionPreference='Stop'; Set-Content a.txt x; Move-Item a.txt b.txt; " \
             "Rename-Item b.txt c.txt; Remove-Item c.txt; " \
             "New-Item -ItemType Directory d | Out-Null; Set-Content d/f.txt x; Remove-Item -Recurse d; " \
             "if ((Test-Path a.txt) -or (Test-Path b.txt) -or (Test-Path c.txt) -or (Test-Path d)) { exit 1 }; " \
             "'FILE_OPERATIONS_OK'"
    argv = [*sandbox.launch(REAL, root, state, policy), "sandbox", *sandbox.check_arguments(policy, "inventory"),
            *codex.command_environment(table), "--", str(host.powershell()),
            "-NoProfile", "-NonInteractive", "-Command", script]
    result = subprocess.run(argv, cwd=root, env=table | {"CODEX_HOME": str(state)},
                            capture_output=True, text=True, timeout=40)
    assert result.returncode == 0 and result.stdout.strip() == "FILE_OPERATIONS_OK", (result.stdout, result.stderr)


@pytest.mark.codex
def test_real_node_modules_and_linked_workers_match_unboxed_without_a_bootstrap(tmp_path):
    node = shutil.which("node")
    if not REAL.is_file() or not node:
        pytest.skip("Codex and Node are needed")
    root, state = tmp_path / "work", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    (root / "local.cjs").write_text('module.exports="LOCAL_OK"')
    (root / "main.cjs").write_text('console.log(require("./local.cjs"))')
    (root / "local.mjs").write_text('export default "ESM_OK"')
    (root / "main.mjs").write_text('import v from "./local.mjs"; console.log(v)')
    for folder in ("store/package", "store/dependency"):
        (root / folder).mkdir(parents=True)
    (root / "store/dependency/value.cjs").write_text('module.exports="CANONICAL_DEPENDENCY"')
    (root / "store/package/main.cjs").write_text(
        'const {Worker,isMainThread}=require("node:worker_threads");'
        'if(isMainThread){new Worker(__filename)}else{console.log(require("../dependency/value.cjs"))}')
    table = codex.Codex()._set_table(root, "inventory")
    sandbox.prepare(root, table)
    policy = sandbox.profile(None, "inventory", REAL, root)
    head = [*sandbox.launch(REAL, root, state, policy), "sandbox", *sandbox.check_arguments(policy, "inventory"),
            *codex.command_environment(table), "--", node]
    cases = [["main.cjs"], ["-e", 'console.log(require("./local.cjs"))'], ["main.mjs"]]
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(root / "store/package"), str(root / "linked-package"))
        else:
            (root / "linked-package").symlink_to("store/package", target_is_directory=True)
        cases.append(["linked-package/main.cjs"])
    except OSError:
        pass  # The ordinary-script controls still run on accounts without link creation rights.
    for args in cases:
        baseline = subprocess.run([node, *args], cwd=root, env=table, capture_output=True, text=True, timeout=15)
        if args == ["linked-package/main.cjs"] and baseline.returncode:
            continue  # Windows can refuse an untrusted mount even unboxed (WinError 448).
        assert baseline.returncode == 0, baseline.stderr
        result = subprocess.run([*head, *args], cwd=root, env=table | {"CODEX_HOME": str(state)},
                                capture_output=True, text=True, timeout=40)
        assert (result.returncode, result.stdout, result.stderr) == (0, baseline.stdout, baseline.stderr)


@pytest.mark.windows
@pytest.mark.codex
def test_real_windows_git_search_reads_an_sdk_without_write_access(tmp_path, monkeypatch):
    if not REAL.is_file():
        pytest.skip("Codex is not installed")
    from harmonify.system import win32

    data = Path(win32.program_data())
    with tempfile.TemporaryDirectory(prefix="harmonify-sdk-search-", dir=data) as owned:
        tools = Path(owned) / "tools"
        component = tools / "sdk/default/openharmony/ets/component"
        component.mkdir(parents=True)
        declaration = component / "api.ts"
        declaration.write_text("onMove\n")
        monkeypatch.setattr(config, "harmonyos_tools_dir", lambda: tools)
        root, state = tmp_path / "round", tmp_path / "state"
        for name in ("tmp", "home", "appdata", "localappdata"):
            (root / ".harmonify" / name).mkdir(parents=True, exist_ok=True)
        state.mkdir()
        pattern = root / "pattern.txt"
        pattern.write_text("onMove\n")
        policy = sandbox.profile(None, "inventory", REAL, root)
        table = codex.Codex()._set_table(root, "inventory")
        code = '''import pathlib,sys
from harmonify.agent.hmfy.search import _git_grep
root=pathlib.Path(sys.argv[1]);result=_git_grep(sys.argv[2],root,False)
assert result.returncode==0 and "api.ts:1:onMove" in result.stdout, (result.stdout,result.stderr)
try: (root/"api.ts").write_text("tampered")
except OSError: pass
else: raise AssertionError("SDK became writable")
print("SDK_SEARCH_OK")
'''
        argv = [*sandbox.launch(REAL, root, state, policy), "sandbox", *sandbox.check_arguments(policy, "inventory"),
                *codex._c("approval_policy", "never"), *codex.command_environment(table),
                "--", sys.executable, "-I", "-c", code, str(component), str(pattern)]
        result = subprocess.run(argv, cwd=root, env=table | {"CODEX_HOME": str(state)},
                                capture_output=True, text=True, timeout=40)
        assert result.returncode == 0 and result.stdout.strip() == "SDK_SEARCH_OK", (result.stdout, result.stderr)
        assert declaration.read_text() == "onMove\n"


@pytest.mark.codex
@pytest.mark.parametrize("replace_values", [False, True])
def test_real_runtime_mailbox_sdk_and_readonly_replies(tmp_path, monkeypatch, outside_temp, replace_values):
    """Production setup precedes atomic values replacement; only exact trusted replies count as expected changes."""
    if not REAL.is_file():
        pytest.skip("Codex is not installed")
    m, b, seen = migration(outside_temp / "Projects"), codex.Codex(), []
    monkeypatch.setattr(b, "program", lambda: REAL)
    sdk = outside_temp / "sdk-install/sdk"
    sdk.mkdir(parents=True)
    declaration = sdk / "api.d.ts"
    declaration.write_text("export declare const sandbox: boolean;\n")
    monkeypatch.setattr(config, "harmonyos_tools_dir", lambda: sdk.parent)
    relay = SimpleNamespace(token="fixture-token", masked=lambda x: x, log=lambda *a: None)
    forwarded_env, responses, started = {}, [], []

    def start(argv, **kwargs):
        process = subprocess.Popen(argv, **kwargs)
        started.append(process)
        return process

    run = forwarder(start, lambda: forwarded_env, m.work, threading.Event())

    def forward(args):
        seen.append(args)
        code, out = run(args)
        responses.append({"code": code, "out": out})
        return code, out

    box = Mailbox(relay, m.data / "relay", forward)
    box.start()
    protected = box.replies / "protected.json"
    protected.write_text("protected")
    if sys.platform == "darwin":
        account_temp = tmp_path / "account-temp"
        account_temp.mkdir()
        (account_temp / "xcrun_db").write_bytes(b"owned account cache")
        monkeypatch.setattr(os, "confstr", lambda key: str(account_temp))
    if replace_values:
        agent_loop.write_values(m.data, "migrate", {"HARMONIFY_MAILBOX": "stale values"})
    codex.own_home().mkdir(parents=True, exist_ok=True)
    policy = sandbox.profile(m, "migrate", REAL, m.work)
    table = b._set_table(m.work, "migrate")
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in box.replies.iterdir()}
    try:
        # This is agent_loop's order, including the containment setup before the final write.
        sandbox.check(REAL, policy, "migrate", m.work, m.data / "trusted-check", table, b.tool_env())
        written = agent_loop.write_agent_files(m.work, (0, relay.token, "fixture.bundle"), source_device="none",
                                              mailbox=box.folder, platform="android")
        forwarded_env.update(system_env.allowed() | {k: v for k, v in written.items() if k != "HARMONIFY_MAILBOX"})
        # agent_loop recreates temp after preparing env/permissions. Never retain a setup-time mount of this inode.
        files.remove_tree(m.work, ".harmonify/tmp")
        files.make_beneath(m.work, ".harmonify/tmp")
        # Use the same post-temp hook as agent_loop, with real native execution beneath it.
        b.current = codex.Limits([], [], {"migrate": table}, permissions={"migrate": policy})
        route, real_check = {}, sandbox.check_tools

        def checked(*args):
            route.update(real_check(*args))

        monkeypatch.setattr(sandbox, "check_tools", checked)
        b.check_commands(m, "migrate", b.tool_env())
        # Both real mailbox calls must reuse one live server on POSIX. A fresh helper per request would return
        # the same text but add Python startup and imports to every phone command.
        if hasattr(os, "fork") and hasattr(socket, "send_fds"):
            assert len(started) == 1 and started[0].poll() is None
        forwarding_processes = [{"pid": p.pid, "running": p.poll() is None} for p in started]
        code = """import pathlib,sys
sdk, reply = map(pathlib.Path, sys.argv[1:])
assert "export declare" in sdk.read_text()
for p in (sdk, reply):
 try: p.write_text("tampered")
 except OSError: pass
"""
        argv = [*sandbox.launch(REAL, m.work, m.data / "trusted-check", policy),
                "sandbox", *sandbox.check_arguments(policy, "migrate"),
                *codex._c("approval_policy", sandbox.APPROVAL_POLICY),
                *codex._c("shell_environment_policy.inherit", "none"), *codex._c("shell_environment_policy.set", table),
                "--", sandbox.python(), "-I", "-c", code, str(declaration), str(protected)]
        r = subprocess.run(argv, cwd=m.work, env=b.tool_env(), capture_output=True, text=True, timeout=40)
    finally:
        box.stop()
        for process in started:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)
    after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in box.replies.iterdir()}
    expected = {hashlib.sha256(json.dumps(response).encode()).hexdigest() for response in responses}
    additions = {name: digest for name, digest in after.items() if name not in before}
    unexpected = {name: [before.get(name), after.get(name)] for name in before.keys() | after.keys()
                  if before.get(name) != after.get(name) and not (name in additions and after[name] in expected)}
    evidence = {"code": r.returncode, "stdout": r.stdout, "stderr": r.stderr, "unexpected_changes": unexpected,
                "expected_replies": additions, "requests": seen, "argv": argv, "route": route,
                "forwarding_processes": forwarding_processes,
                "production_order": True, "replaced_existing_values": replace_values}
    (tmp_path / "mailbox-evidence.json").write_text(json.dumps(evidence, indent=2))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not unexpected and len(additions) == 2 and set(additions.values()) == expected
    assert sorted(seen) == [["features"], ["ui", "--harmonify-route-check"]]
    assert declaration.read_text().startswith("export declare")


def test_records_use_the_same_run_route_without_allowing_builds_or_arbitrary_commands(tmp_path):
    seen = []
    relay = SimpleNamespace(token="main-token", masked=lambda x: x, reply=lambda x: None)
    box = Mailbox(relay, tmp_path, lambda args: seen.append(args) or (0, "okay"))
    def answer(request, args, token="main-token"):
        return box.answer(json.dumps({"token": token, "request": request, "args": args}).encode())
    commands = [["feature", "new", "Login"], ["features", "open"], ["verdict", "1", "passed"]]
    for command in commands:
        assert answer("run", command) == {"code": 0, "out": "okay"}
    assert answer("run", ["features", "open"], "build-token") is None
    for request, command in (("project", "feature"), ("run", "build"), ("project", "ui"), ("run", "powershell")):
        assert answer(request, [command]) is None
    assert seen == commands


@pytest.mark.parametrize("ok", [False, True])
def test_hmfy_build_uses_only_the_dedicated_mailbox_request(monkeypatch, capsys, ok):
    from harmonify.agent.hmfy import build, harmonyos

    requests = []
    monkeypatch.setattr(build, "MAILBOX", "fixture mailbox")
    monkeypatch.setattr(harmonyos, "_ask", lambda request: requests.append(request) or (ok, "build result"))
    monkeypatch.setattr(build.hvigor, "build", lambda *a, **kw: pytest.fail("direct build from the command sandbox"))
    with pytest.raises(SystemExit) as e:
        build.build()
    assert e.value.code == (0 if ok else 1) and capsys.readouterr().out == "build result\n"
    assert requests == ["harmonyos-build"]
