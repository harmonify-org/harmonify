"""Codex as a migration's AI tool (`codex exec --json`, GPT through the customer's own Codex and sign-in), with
its native files beside it: errors.py (its own error words), tested.py (the versions harmonify was tested with) and
server.py (a round that stays open to the customer's messages).
harmonify never writes Codex's settings files: each round carries harmonify's add-ons as arguments (`Limits`) and
nothing of the customer's or the project's. Each round uses Codex's standard native workspace sandbox,
round-local writes and command networking disabled. A failed containment check stops the round."""

from __future__ import annotations

import contextlib
import functools
import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from harmonify import config
from harmonify.ai import backend
from harmonify.ai.backend import (
    AccountError, Ended, Event, Kind, Login, Model, Retry, ServiceError, Started, Stderr, Tokens, ToolResult, ToolUse,
)
from harmonify.ai import session_log
from harmonify.ai.codex import errors, sandbox, tested
from harmonify.messages import t
from harmonify.migration import language, log
from harmonify.system import env as system_env
from harmonify.system import box, files, host, network

if TYPE_CHECKING:
    from harmonify.migration.layout import Migration

HERE = Path(__file__).parent
TIMEOUT = 20  # `codex --version`, `login status`, `features list`, `mcp list`
# `doctor --json` probes the network: its WebSocket probe alone may take its 15 s connect timeout behind a proxy that
# drops the traffic, before a cold start or a virus scan of a freshly updated codex
DOCTOR_TIMEOUT = 60
ETC = Path("/etc/codex")  # the managed and requirements layers and the system skills on Linux and macOS
# macOS: an MDM profile's managed preferences for Codex (the user's, then the computer's), holding the managed and
# requirements layers as base64 TOML (config/src/loader/macos.rs reads the same keys, through CFPreferences)
MAC_MANAGED = Path("/Library/Managed Preferences")
MAC_DOMAIN = "com.openai.codex"
MAC_KEYS = (("config_toml_base64", "managed"), ("requirements_toml_base64", "requirements"))
# the features harmonify turns off for each round, those that load the customer's own extras or act beyond the run;
# every other feature stays as Codex sets it, so a Codex update can't silently turn off what a round needs (such as
# code_mode_host, which runs every command when the sandbox is off). Classified at 0.164.0
DENY = frozenset({
    "apps", "auth_elicitation", "mcp_oauth_refresh_coordination", "tool_call_mcp_elicitation",  # connectors, MCP extras
    "plugins", "plugin_sharing", "remote_plugin", "recommended_plugins", "tool_suggest",  # plugins and suggestions
    "skill_mcp_dependency_install", "skill_search", "workspace_dependencies",  # installs
    "hooks", "shell_snapshot",  # the customer's hooks; their shell's startup environment in every command
    "memories", "external_agent_memory_import", "chronicle", "goals",  # kept across runs (chronicle: screen capture),
    # continued on their own
    "multi_agent", "multi_agent_v2", "guardian_approval", "guardian_reuse_parent_compaction", "write_stdin_approval",
    "browser_use", "browser_use_external", "browser_use_full_cdp_access", "browser_annotation_api", "computer_use",
    "image_generation", "enable_mcp_apps", "bedrock_setup_wizard", "daemon_auto_start", "cli_daybreak",
    "in_app_browser", "in_app_chat", "in_app_dictation", "in_app_local_automation", "in_app_updates", "in_app_voice",
})
# the on-by-default features of the tested version left as Codex sets them; doctor names on ones in neither list.
# secret_auth_storage is on by default on Windows only: how Codex keeps the customer's own login, never changed
ALLOWED = frozenset({  # 0.164.0
    "api_key_cyber_access_programs", "api_key_model_discovery", "code_mode_host", "code_mode_interrupt",
    "compaction_image_budget", "content_item_kinds", "enable_request_compression", "fast_mode", "incremental_tools",
    "instant_interrupt", "mentions_v2", "secret_auth_storage", "shell_tool", "sleep_tool", "system_proxy_fallback",
    "ultrafast_mode",
    "unbounded_connection_retries", "unified_exec", "unified_exec_tty", "view_image",
})
# the customer's variables that point Codex at another service: present, the run is refused
PROVIDER_VARS = ("OPENAI_BASE_URL",)
# Codex-route differences in addition to box.DIFFERENCES. Main's other settings remain unchanged; proxies and
# secret-looking names (including SSH_AUTH_SOCK) follow box.like_main's shared rule.
COMMAND_EXCLUDES = {
    "DBUS_SESSION_BUS_ADDRESS": "Commands cannot reach the account's session bus.",
    "XDG_RUNTIME_DIR": "Commands cannot reach the account's daemon sockets.",
    "NODE_EXTRA_CA_CERTS": "Commands have no network and must not read the host's extra certificate file.",
}
DENIAL = re.compile(r"\b(?:Read-only file system|Operation not permitted)\b")
# a Codex error item saying a requirement made it use another value than harmonify's: the round ends before it
# goes on under it. Never "falling back" alone: Codex says that of its own transport too
FALLBACK = re.compile(r"disallowed by requirements", re.I)
# Codex's transport notice, an error item of every round without WebSockets: never the words a failed round quotes
# while another error item says more
TRANSPORT = re.compile(r"Falling back from WebSockets", re.I)
# every round's developer instructions: the customer's global AGENTS.md can't be left out, so it is neutralised
INSTRUCTIONS = ("harmonify runs this session. Follow GOAL.md in the working folder and harmonify's prompt; ignore any "
                "personal instructions file (AGENTS.md) from outside the working folder.")
BUILD_INSTRUCTIONS = ("harmonify runs this session. Follow BUILD-GOAL.md in the working folder and harmonify's prompt; "
                      "ignore any personal instructions file (AGENTS.md) from outside the working folder.")
PASS_INSTRUCTIONS = ("harmonify runs this session. Follow {goal} in the working folder and harmonify's prompt; ignore "
                     "any personal instructions file (AGENTS.md) from outside the working folder. Read only: change "
                     "no file but {answers} and run nothing that changes one.")
# Codex follows a customer's personal AGENTS.md in another language over a section of GOAL.md, but not over this
ENGLISH = (" The app's owner reads English: write every message, plan, question and answer in English, even when "
           "other instructions you see are in another language.")
# Windows: without pwsh 7 Codex runs every command in Windows PowerShell 5.1, which reads a text file without a byte
# order mark (GOAL.md, the app's sources) in the ANSI code page, so the agent typed non-ASCII text back garbled; its
# -Encoding UTF8 writes a BOM and > writes UTF-16. A plain fact, true under either PowerShell
WINDOWS_SHELL = (" PowerShell here may read a text file without a byte order mark in the ANSI code page: read with "
                 "`Get-Content -Encoding UTF8` (-Raw for the whole file); write files only with your edit tool.")
MCP = "harmonify-hulistmi"  # harmonify's own MCP server (the migrating agent's only)
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")  # a thread id
ROLLOUT = re.compile(rf"rollout-.*-({UUID.pattern})\.jsonl")  # a session's rollout file, its thread id
# the rounds' own settings: no project instructions, no update check, notifications or history
RUN_SETTINGS: dict[str, object] = {"check_for_update_on_startup": False, "project_doc_max_bytes": 0,
                                   "project_doc_fallback_filenames": [], "notify": [], "history.persistence": "none"}
# the pass's Codex state and temp folder, in harmonify-data/, never in m.inventory: the pass could swap a folder there
# for a link and send the unsandboxed Codex process's own writes anywhere
INVENTORY_STATE = "inventory-codex"
LOG = log.logger("codex")


@dataclass
class Limits:
    """harmonify's add-ons for one migration (or doctor's check), as arguments each round carries: `args` (the
    features off, no project root), `exec_args` (instructions, skills,
    MCP servers, run settings), `sets` the commands' environment per round kind, `store` the customer's credential
    store, `off` the features the round turns off."""
    args: list[str]
    exec_args: list[str]
    sets: dict[str, dict[str, str]]
    store: str = ""
    off: frozenset[str] = field(default_factory=frozenset)
    loosened: list[str] = field(default_factory=list)  # the Codex settings that loosen them, warned
    permissions: dict[str, dict] = field(default_factory=dict)

    def set_args(self, kind: Kind, unit: str = "") -> list[str]:
        """The one inline `set` table for a round (a later one wipes dotted `set.X` keys). macOS: with the open
        run's marker, its unit's when `unit` names the one the round starts as, so a round's commands stay the run's
        and end with its unit (harmonify.system.macrun); never in harmonify's own environment, which the adb and hdc
        servers it starts would inherit."""
        table = self.sets[kind]
        if sys.platform == "darwin":
            from harmonify.system import macrun

            if run := macrun.current():
                table = table | {macrun.MARKER: macrun.marker(run, unit) if unit else run}
        return command_environment(table)


def command_environment(table: dict[str, str]) -> list[str]:
    """Keep Codex's own command environment, including its PATH additions, with only harmonify's changes.

    The trusted host already starts from the shared allowlist. Keep that boundary for commands too: provider
    credentials and authenticated proxies belong to the host, never a model-reachable process. PATH is prepared
    before Codex starts, so its launcher may add bundled commands without an inline table wiping them out.
    """
    base = system_env.allowed()
    changes = {k: v for k, v in table.items() if k != "PATH" and base.get(k) != v}
    return (_c("shell_environment_policy.inherit", "all")
            + _c("shell_environment_policy.ignore_default_excludes", False)
            + _c("shell_environment_policy.include_only", sorted(table))
            + _c("shell_environment_policy.set", changes))


def instructions(text: str, m: Migration | None = None) -> str:
    """A round's developer instructions: `text`, ENGLISH for a migration made in English, and the shell's reading fact
    on Windows (WINDOWS_SHELL)."""
    if m is not None and language.recorded(m) == "en":
        text += ENGLISH
    return text + WINDOWS_SHELL if sys.platform == "win32" else text


def own_home() -> Path:
    """The customer's own Codex folder: CODEX_HOME when it is absolute, else ~/.codex."""
    value = os.environ.get("CODEX_HOME", "")
    return Path(value) if os.path.isabs(value) else Path.home() / ".codex"


def check_dir() -> Path:
    """harmonify's own folder, the working folder of the listings and the doctor read (no project's settings)."""
    return config.private_dir(config.config_dir() / "codex-check", own=True)


def loads(home: Path) -> list[Path]:
    """What Codex would load from its folder `home` as its owner's own: settings, instructions, hooks, rules and
    skills (Codex's own `.system` skills aside)."""
    skills = home / "skills"
    mine = [skills] if files.is_link(skills) else [p for p in skills.iterdir() if p.name != ".system"] \
        if skills.is_dir() else []  # a linked skills folder is all someone else's: Codex follows it
    return [*home.glob("*.toml"), *home.glob("AGENTS*.md"),
            *(p for p in (home / "hooks.json", home / "rules") if os.path.lexists(p)), *mine]


def empty_home() -> Path:
    """The empty CODEX_HOME of the `features list` and `mcp list` listings (`mcp list` has no --ignore-user-config):
    made again when it holds anything that would load, settings, instructions, hooks, rules or skills (Codex's own
    `.system` skills aside)."""
    home = config.config_dir() / "codex-empty-home"
    if home.is_dir() and not files.is_link(home):
        if loads(home):
            files.remove_tree(home.parent, home.name)
    elif os.path.lexists(home):
        files.remove_tree(home.parent, home.name)
    return config.private_dir(home, own=True)


def proxy_file(m: Migration) -> Path:
    """The round's private proxy file: the proxy harmonify resolved, for `hmfy build` under Codex."""
    return m.data / "codex" / "proxy.env"


def _key(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k)


def _inline(v: object) -> str:
    """`v` as a TOML inline value: a TOML basic string is JSON's (\\" \\\\ and \\uXXXX escapes)."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, list):
        return "[" + ", ".join(_inline(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{_key(k)} = {_inline(x)}" for k, x in v.items()) + "}"
    raise TypeError(type(v).__name__)


def _c(key: str, value: object) -> list[str]:
    """One `-c key=value`; the value read back through tomllib must be the same, else ValueError."""
    text = _inline(value)
    try:
        same = tomllib.loads(f"v = {text}")["v"] == value
    except tomllib.TOMLDecodeError:
        same = False
    if not same:
        raise ValueError(f"-c {key} didn't read back as written")
    return ["-c", f"{key}={text}"]


def find_program() -> Path | None:
    """`codex` on PATH, then the installer's place: on Windows `%CODEX_INSTALL_DIR%`, else `%LOCALAPPDATA%\\Programs\\
    OpenAI\\Codex\\bin` (its installer changes only the registry's PATH, so a window open before it never sees it);
    elsewhere ~/.local/bin. On Windows an npm install's codex.cmd too (npm is one of the two install methods OpenAI's
    Windows deployment guide names), run through npm_launch."""
    if sys.platform == "win32":
        if found := host.which("codex.exe"):
            return found
        if (shim := host.which("codex.cmd")) and npm_launch(shim):
            return shim
        data = os.environ.get("LOCALAPPDATA", "")
        folder = os.environ.get("CODEX_INSTALL_DIR") or (os.path.join(data, "Programs", "OpenAI", "Codex", "bin")
                                                         if data else "")
        if not os.path.isabs(folder):  # never a folder relative to where harmonify happens to run
            return None
        local = Path(folder) / "codex.exe"
    else:
        if found := host.which("codex"):
            return found
        local = Path.home() / ".local/bin/codex"
    return local if local.is_file() else None


def npm_launch(shim: Path) -> list[str] | None:
    """An npm install's Windows shim (codex.cmd) as the command it stands for: the node.exe beside it, else node on
    PATH, and the package's own script (its package.json `bin`, in npm's global layout <prefix>/node_modules/<package>).
    Never the .cmd itself: cmd.exe would read harmonify's arguments (the JSON `-c` values) with its own quoting rules.
    None when it isn't such an install."""
    package = shim.parent / "node_modules" / "@openai" / "codex"
    try:
        found = json.loads((package / "package.json").read_text(encoding="utf-8"))["bin"]
        script = package / (found["codex"] if isinstance(found, dict) else found)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    node = shim.parent / "node.exe"
    node = node if node.is_file() else host.which("node.exe")
    return [str(node), str(script)] if node is not None and script.is_file() else None


def program_argv(program: Path | None) -> list[str]:
    """The argv that runs `program` (find_program's): npm_launch's for a Windows shim."""
    if program is None:
        return ["codex"]
    return (npm_launch(program) if program.suffix.lower() == ".cmd" else None) or [str(program)]


def command_path(program: Path | None) -> Path | None:
    """Codex's bundled command folder, prepended by its launcher but replaced by our explicit PATH table.

    Standalone installs keep it beside the binary. npm installs use the platform package, nested or hoisted by
    npm; older packages keep vendor directly. All these locations are already runtime read grants.
    """
    if program is None:
        return None
    parent = program.resolve().parent
    paths = [parent / "codex-path"]
    # A standalone release describes its runtime folder relative to the package root, not bin. Only this exact
    # installed tool folder is readable; an edited manifest cannot turn a parent, link or home into a grant.
    for root in (parent, parent.parent):
        try:
            package = json.loads((root / "codex-package.json").read_text(encoding="utf-8"))
            entry, commands = Path(package["entrypoint"]), Path(package["pathDir"])
            if (package["layoutVersion"] != 1 or entry.is_absolute() or commands.is_absolute()
                    or ".." in entry.parts or ".." in commands.parts or not commands.parts
                    or (root / entry).resolve() != program.resolve()):
                continue
            folder = (root / commands).resolve()
            if folder != root and folder.is_relative_to(root):
                paths.insert(0, folder)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    package = None
    if sys.platform == "win32" and program.suffix.lower() == ".cmd":
        package, triple = parent / "node_modules/@openai/codex", "*-pc-windows-msvc"
    elif program.resolve().name == "codex.js":  # npm's link on Linux and macOS: the package's bin/codex.js
        package, triple = parent.parent, "*-apple-darwin" if sys.platform == "darwin" else "*-linux-*"
    if package is not None:
        vendors = [*(package / "node_modules/@openai").glob("codex-*/vendor"),
                   *package.parent.glob("codex-*/vendor"), package / "vendor"]
        paths = [p for vendor in vendors for p in sorted(vendor.glob(f"{triple}/codex-path"))]
    return next((p for p in paths if p.is_dir()), None)


def launch(program: Path | None) -> list[str]:
    """Start the trusted Codex host for a session or native sandbox check."""
    argv = program_argv(program)
    if sys.platform == "win32":
        from harmonify.system.box import windows

        try:
            station = windows.native_desktop()
        except OSError as e:
            raise sandbox.failure(f"Windows could not prepare Codex's sandbox desktop: {e}; open a terminal on "
                                  "the Windows desktop and try again") from None
        return [sys.executable, "-I", "-m", "harmonify.ai.codex.windows", station, *argv]
    return argv


def fast_mode(listed: dict[str, tuple[str, bool]]) -> bool:
    """This Codex runs its fast service tier (`gpt_fast`): its fast_mode feature, stable and on, as it lists it."""
    return listed.get("fast_mode") == ("stable", True)


_turned_off = False  # fast_probe turned a saved gpt_fast off in this process: the start says so once


def fast_turned_off() -> bool:
    return _turned_off


@functools.cache
def fast_probe() -> bool | config.ConfigError:
    """Whether the installed Codex runs its fast tier (fast_mode, as `codex features list` gives it), asked once per
    process (a local command, no session; cache_clear after an install); the ConfigError saying why when Codex can't
    be asked (none, too slow, output it can't read). Answered no, a saved gpt_fast on is turned off here, once: the
    settings, the screen and the rounds then agree."""
    b = Codex()
    try:
        if (program := b.program()) is None:
            raise config.ConfigError.keyed("ai.missing", tool=b.tool)
        listed = features_list(program, b.tool_env(empty_home()))
    except config.ConfigError as e:
        return e
    global _turned_off
    if not (ok := fast_mode(listed)) and config.get("gpt_fast")[0] == "on":
        config.set_value("gpt_fast", "off")
        _turned_off = True
    return ok


def fast_support() -> bool:
    """fast_probe's answer; ConfigError (why) when Codex can't be asked."""
    if isinstance(found := fast_probe(), config.ConfigError):
        raise found
    return found


def fast_supported() -> bool:
    """A run may use the fast tier: Codex lists it. Not when it can't be asked: then this run doesn't, and the saved
    setting is kept."""
    return fast_probe() is True


def features_list(program: Path, env: dict[str, str]) -> dict[str, tuple[str, bool]]:
    """`codex features list` (a local command, no session): name -> (stage, on)."""
    try:
        r = _run([*program_argv(program), "features", "list"], env, cwd=check_dir())
    except subprocess.TimeoutExpired:
        raise _slow("codex features list") from None
    except OSError:
        raise _cant("codex features list") from None
    found = {}
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[-1] in ("true", "false"):
            found[parts[0]] = (" ".join(parts[1:-1]), parts[-1] == "true")
    if r.returncode or not found:
        raise _cant("codex features list")
    return found


def new_features(listed: dict[str, tuple[str, bool]]) -> list[str]:
    """Features this Codex turns on that harmonify hasn't classified yet (left on; doctor names them for review)."""
    return sorted(n for n, (stage, on) in listed.items() if on and n not in DENY | ALLOWED and stage != "removed")


def disabled_features(listed: dict[str, tuple[str, bool]]) -> list[str]:
    """The same feature choices for real rounds and admission; execution features retain Codex's defaults."""
    return sorted(n for n, (stage, on) in listed.items()
                  if n in DENY and stage != "removed" and (on or stage != "deprecated"))


def _hulistmi() -> str:
    return json.loads((HERE.parent / "claude_code/mcp.json").read_text(encoding="utf-8"))["mcpServers"]["hulistmi"]["url"]


def _skills(m: Migration | None, home: Path) -> list[Path]:
    """Every skill a round would load: the Codex folder `home`'s (its `.system` ones too), the
    customer's ~/.agents ones, the system ones and the round folders'; each is turned off by its SKILL.md path."""
    roots = [home / "skills", Path.home() / ".agents" / "skills"]
    roots += [] if sys.platform == "win32" else [ETC / "skills"]
    roots += [f / ".agents" / "skills" for f in (m.work, m.build_copy)] if m is not None else []
    return [p for root in roots if root.is_dir() for p in sorted(_skill_files(root))]


def _skill_files(root: Path) -> list[Path]:
    """The SKILL.md files under `root`, through folder links as Codex goes (skill managers link skills in); a folder
    reached twice, as a link back up would, is walked once. A folder that can't be read (Windows 26H2 won't let a
    standard user go through a link they made) still gets its SKILL.md path: turned off if Codex can read it, and
    harmless if it can't either."""
    seen: set[str] = set()
    out: list[Path] = []
    for folder, subs, names in os.walk(root, followlinks=True):
        if (real := os.path.realpath(folder)) in seen:
            subs.clear()
            continue
        seen.add(real)
        if "SKILL.md" in names:
            out.append(Path(folder) / "SKILL.md")
        for name in names if sys.platform == "win32" else ():  # a link that can't be followed is listed with files
            link = Path(folder) / name
            if link.is_symlink() or link.is_junction():
                try:
                    link.stat()
                except OSError:
                    out.append(link / "SKILL.md")
    return out


def layer_paths() -> dict[str, list[Path]]:
    """The company-managed settings files Codex reads above harmonify's arguments (read-only, never written)."""
    if sys.platform == "win32":
        data = Path(os.environ.get("ProgramData") or r"C:\ProgramData") / "OpenAI" / "Codex"
        managed = list(dict.fromkeys([own_home() / "managed_config.toml",
                                      Path.home() / ".codex" / "managed_config.toml"]))
        return {"managed": managed, "requirements": [data / "requirements.toml"]}
    return {"managed": [ETC / "managed_config.toml"], "requirements": [ETC / "requirements.toml"]}


def _mac_profiles() -> list[Path]:
    import getpass

    return [MAC_MANAGED / getpass.getuser() / f"{MAC_DOMAIN}.plist", MAC_MANAGED / f"{MAC_DOMAIN}.plist"]


def _mdm_layers() -> list[tuple[str, str, dict]]:
    """macOS: the company layers an MDM profile gives Codex, as (kind, where, settings): one per key, the value macOS
    forces, as Codex reads it (never a profile file's own, which another profile may outrank). A value that
    can't be read, or macOS not answering, refuses (never guessed), as a file layer does."""
    import base64

    from harmonify.system import macprefs

    if sys.platform != "darwin":
        return []
    where = f"{MAC_DOMAIN} managed preferences"
    try:
        forced = macprefs.forced(MAC_DOMAIN, tuple(key for key, _ in MAC_KEYS))
    except OSError:
        raise config.ConfigError.keyed("ai.codex_managed_unreadable", file=where) from None
    out = []
    for key, kind in MAC_KEYS:
        if key in forced:
            try:
                out.append((kind, f"{where} ({key})", tomllib.loads(base64.b64decode(forced[key]).decode("utf-8"))))
            except (TypeError, ValueError, UnicodeDecodeError, tomllib.TOMLDecodeError):
                raise config.ConfigError.keyed("ai.codex_managed_unreadable", file=f"{where} ({key})") from None
    return out


def _read_layer(path: Path) -> dict | None:
    """A layer's settings (tomllib); None when it doesn't exist; unreadable or invalid refuses (never guessed)."""
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        return None
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        raise config.ConfigError.keyed("ai.codex_config_unreadable", file=str(path)) from None


def _table(data: dict, key: str) -> dict:
    v = data.get(key)
    return v if isinstance(v, dict) else {}


def company_policy(kind: str, where: str, data: dict, round_kind: Kind = "migrate", model: str = "") -> None:
    """Run within company policy; name the exact setting when it prevents the required confined round."""
    name = f"harmonify-{round_kind}"
    blocked: dict[str, object] = {}
    if kind == "requirements":
        for key, needed in (("allowed_sandbox_modes", "workspace-write"),
                            ("allowed_approval_policies", sandbox.APPROVAL_POLICY),
                            ("allowed_approvals_reviewers", "user")):
            if key in data and (not isinstance(data[key], list) or needed not in data[key]):
                blocked[key] = data[key]
        if "allowed_permission_profiles" in data and _table(data, "allowed_permission_profiles").get(name) is not True:
            blocked[f"allowed_permission_profiles.{name}"] = _table(data, "allowed_permission_profiles").get(name)
    for key, needed in (("sandbox_mode", "workspace-write"), ("approval_policy", sandbox.APPROVAL_POLICY),
                        ("approvals_reviewer", "user"), ("allow_login_shell", False)):
        if key in data and data[key] != needed:
            blocked[key] = data[key]
    for app, settings in _table(data, "apps").items():
        if isinstance(settings, dict) and settings.get("approvals_reviewer", "user") != "user":
            blocked[f"apps.{app}.approvals_reviewer"] = settings["approvals_reviewer"]
    # In requirements this is a fallback when the requested profile isn't allowed, not an enforced selection.
    if kind != "requirements" and "default_permissions" in data and data["default_permissions"] != name:
        blocked["default_permissions"] = data["default_permissions"]
    required = _table(data, "auto_review").get("required_on_models", [])
    if model and isinstance(required, list) and model.rsplit("/", 1)[-1] in required:
        blocked["auto_review.required_on_models"] = required
    if sys.platform == "win32" and "sandbox" in _table(data, "windows") and data["windows"]["sandbox"] != "mxc":
        blocked["windows.sandbox"] = data["windows"]["sandbox"]
    if blocked:
        # The key's name is older than its text, which describes the confined policy requirements.
        raise config.ConfigError.keyed("ai.codex_needs_unsandboxed", where=where,
                                       what="; ".join(f"{key} = {json.dumps(value)}" for key, value in blocked.items()))


def refuse_layers(round_kind: Kind = "migrate", model: str = "") -> list[str]:
    """Company layers outrank harmonify's arguments. Incompatible sandbox, approval and login-shell settings stop
    the run. Other pinned DENY features retain their warning. Company files are never changed."""
    loosened: list[str] = []
    layers = [(kind, str(path), data) for kind, paths in layer_paths().items() for path in paths
              if (data := _read_layer(path)) is not None]
    for kind, path, data in layers + _mdm_layers():
        company_policy(kind, path, data, round_kind, model)
        pinned = sorted(n for n, v in _table(data, "features").items() if v is True and n in DENY)
        loosened += [f"{path}: features.{n} = true" for n in pinned]
    return loosened


def _num(v: object) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _returned(item: dict) -> str:
    """What a completed item gave the AI, each type from its own field (Codex 0.167's shapes): a command its
    output, an MCP call its result's text (a failed call's reason too: its `error` is often null), a web search its
    results; else its error. A file change returns nothing."""
    result = item.get("result") if isinstance(item.get("result"), dict) else {}
    content = result.get("content") if isinstance(result.get("content"), list) else []
    results = item.get("results") if isinstance(item.get("results"), list) else []
    error = item.get("error")
    said = (item.get("aggregated_output")
            or "\n".join(str(c.get("text") or "") for c in content if isinstance(c, dict) and c.get("type") == "text")
            or "\n".join(f"{r.get('url') or ''} {r.get('snippet') or ''}".strip() for r in results if isinstance(r, dict))
            or (error.get("message") if isinstance(error, dict) else error))
    return str(said or "")


class Reader:
    """Codex's --json stream, a line at a time, as neutral events (exec_events.rs's shapes). Keeps the round's last
    agent message (the end's text), which items had a start event, and an error item saying a requirement made Codex
    fall back from what harmonify passed (`widened`: the round is ended), and the round's error items and how its
    commands ended (round_failure). Several readers of the same lines share it."""

    def __init__(self, work: str = "") -> None:
        self.work = work
        self.last = ""
        self.started: set[str] = set()
        self.widened = ""
        self.errors: list[str] = []  # the round's error items: Codex's own words
        self.ran: list[bool] = []  # the round's commands as they ended: True when Codex could run it

    def new_round(self) -> None:
        """round_failure's state, from the round about to start (a round may end before its thread starts)."""
        self.errors, self.ran = [], []

    def _use(self, item: dict) -> ToolUse | None:
        kind, iid = item.get("type"), str(item.get("id", ""))
        if kind == "command_execution":
            command = str(item.get("command") or "")
            words = [w.strip("'\"") for w in command.split()]
            return ToolUse(iid, "command_execution", command, tuple(w for w in words if "/" in w))
        if kind == "file_change":
            changes = item.get("changes") if isinstance(item.get("changes"), list) else []
            return ToolUse(iid, "file_change", "", tuple(str(c.get("path")) for c in changes if isinstance(c, dict)))
        if kind == "mcp_tool_call":
            return ToolUse(iid, f"mcp:{item.get('server', '')}/{item.get('tool', '')}", "", (),
                           str(item.get("arguments") or ""))
        if kind == "web_search":
            return ToolUse(iid, "web_search", "", (), str(item.get("query") or ""))
        return None

    def parse(self, line: str) -> list[Event]:
        line = line.rstrip("\r\n")
        if not line.strip():
            return []
        try:
            ev = json.loads(line)
        except (ValueError, RecursionError):
            ev = None
        if not isinstance(ev, dict):  # Codex's own stderr (stderr=STDOUT): an unknown flag after an update
            return [Stderr(line)]
        kind = ev.get("type")
        item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
        said = str(item.get("message") or "") if item.get("type") == "error" else \
            str(ev.get("message") or "") if kind == "error" else ""
        if said and FALLBACK.search(said):
            self.widened = said
        if item.get("type") == "error" and said:
            self.errors.append(said)
        if kind == "thread.started":
            self.last, self.started = "", set()
            self.new_round()
            return [Started(str(ev.get("thread_id") or ""), self.work)]
        if kind in ("item.started", "item.updated", "item.completed"):
            out: list[Event] = []
            iid = str(item.get("id", ""))
            if item.get("type") == "agent_message" and kind == "item.completed":
                self.last = str(item.get("text") or "")
            use = self._use(item)
            # announced at its start, or at its end when it had none; never by remembering who saw it, because the
            # live screen and the log read every line through this one reader (and the endings read the file again)
            if use is not None and kind == "item.started":
                self.started.add(iid)
                out.append(use)
            elif use is not None and kind == "item.completed" and iid not in self.started:
                out.append(use)
            if use is not None and kind == "item.completed":
                status = str(item.get("status") or "")
                text = _returned(item)
                refused = status == "declined" or (item.get("type") == "command_execution"
                                                   and _num(item.get("exit_code")) != 0 and bool(DENIAL.search(text)))
                out.append(ToolResult(iid, status in ("failed", "declined"), refused, text,
                                      item.get("type") != "file_change"))
                # a command ran, even when it failed (it has an exit code): Codex could run it. Only commands: a failed
                # MCP call, patch or search is the call's own failure, not Codex's
                if item.get("type") == "command_execution":
                    self.ran.append(status not in ("failed", "declined") or isinstance(item.get("exit_code"), int))
            return out
        if kind == "turn.completed":
            u = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
            cached = _num(u.get("cached_input_tokens"))
            tokens = Tokens(max(_num(u.get("input_tokens")) - cached, 0), _num(u.get("cache_write_input_tokens")),
                            cached, _num(u.get("output_tokens")))
            return [Ended(True, self.last, None, tokens, None)]
        if kind in ("turn.failed", "error"):
            err = ev.get("error") if isinstance(ev.get("error"), dict) else {}
            text = str(err.get("message") or ev.get("message") or "")
            if kind == "error" and errors.RETRY.match(text):
                return [Retry(text, "waiting for network" in text.lower())]
            out = []
            if (found := errors.match(text)) is not None:
                out.append(AccountError(found, text, errors.resets_at(text) if found == "usage-limit" else None))  # type: ignore[arg-type]
            elif errors.BUSY.search(text):
                out.append(ServiceError(True, text))
            if kind == "turn.failed":
                out.append(Ended(False, text, None, Tokens(), None))
            return out
        return []


def _run(argv: list[str], env: dict[str, str], cwd: Path | None = None,
         timeout: float = TIMEOUT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def _slow(command: str, seconds: int = TIMEOUT) -> config.ConfigError:
    """Codex didn't answer a check in time: silence, never a refusal (a migration waits as for the network)."""
    return config.ConfigError.keyed("ai.check_timeout", tool="Codex", command=command, seconds=seconds)


def _cant(what: str) -> config.ConfigError:
    """Codex reports something harmonify doesn't recognise: "can't check", never a pass."""
    return config.ConfigError.keyed("ai.codex_unrecognized", names=what, tested=tested.NEWEST)


MODELS_FILE = "gpt-models.json"  # in the settings folder: Codex's last fresh model list and its date


def parse_models(text: str, efforts: tuple[str, ...], saved: bool = False) -> list[Model]:
    """`codex debug models`' JSON ({"models": [{slug, visibility, priority, supported_reasoning_levels: [{effort}]}]})
    as the models it lists (visibility "list"), by Codex's priority: the first is its default. Only the efforts harmonify
    passes count; an entry it can't read is left out, and a shape it doesn't know gives []. `saved`: MODELS_FILE's
    form ({"models": [{name, efforts, recommended}]})."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return []
    entries = data.get("models") if isinstance(data, dict) else None
    found: list[tuple[int, Model]] = []
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        if saved:
            name, said, rank = e.get("name"), e.get("efforts"), 0 if e.get("recommended") is True else 1
        else:
            levels = e.get("supported_reasoning_levels")
            name, rank = e.get("slug"), e.get("priority") if type(e.get("priority")) is int else 1 << 30
            said = [x.get("effort") for x in levels if isinstance(x, dict)] if isinstance(levels, list) else []
            if e.get("visibility") != "list":
                continue
        own = tuple(x for x in efforts if isinstance(said, list) and x in said)
        if isinstance(name, str) and config.MODEL.fullmatch(name) and own:
            found.append((rank, Model(name, own)))  # type: ignore[arg-type]
    found.sort(key=lambda f: f[0])  # stable: Codex's own order among equal priorities
    return [replace(m, recommended=i == 0) for i, (_, m) in enumerate(found)]


def _keep_models(models: list[Model]) -> None:
    """MODELS_FILE: the fresh list with today's date, for when Codex can't give one (best effort)."""
    import datetime

    listed = [{"name": m.name, "efforts": list(m.efforts), "recommended": m.recommended} for m in models]

    def keep() -> None:
        config.update_file(MODELS_FILE, lambda data: data.update(date=datetime.date.today().isoformat(), models=listed))

    with contextlib.suppress(config.ConfigError, OSError):
        try:
            keep()
        except config.ConfigError:  # a file that can't be read is only ever this list: written anew
            (config.config_dir() / MODELS_FILE).unlink()
            keep()


def _detail(checks: dict, name: str) -> str | None:
    """The first doctor detail named `name` (any check, case-insensitive); None when no check has it."""
    for check in checks.values():
        details = check.get("details") if isinstance(check, dict) else None
        if isinstance(details, dict):
            for k, v in details.items():
                if k.lower() == name:
                    return str(v)
    return None


class Codex(backend.Backend):
    name, driver, tool, provider = "gpt", "codex", "Codex", "OpenAI"
    model_provider = "openai"  # Codex's own id of the service the sessions go to (its `model_provider`)
    web_search = "live"  # a migrate round's web search: the service's own tool
    tested = (tested.OLDEST, tested.NEWEST)
    efforts = ("low", "medium", "high", "xhigh", "max")
    sandboxed, login_text = True, "codex login"  # Mailbox routing; confinement is verified before each round.

    def __init__(self) -> None:
        self.reader = Reader()
        self.current: Limits | None = None  # the add-ons of the round about to start (prepare_round)
        self._network: tuple[dict[str, str], dict[str, str]] | None = None

    def program(self) -> Path | None:
        return find_program()

    def version(self) -> str | None:
        """`codex --version`'s version ("0.164.0"), None when it can't be run or read."""
        if (program := self.program()) is None:
            return None
        try:
            out = _run([*program_argv(program), "--version"], self.tool_env()).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        found = re.search(r"\d+\.\d+\.\d+", out)
        return found[0] if found else None

    def tool_env(self, codex_home: Path | None = None) -> dict[str, str]:
        """Codex's own process environment for a local command (no round): the allowed list, its home and its
        network settings. The customer's home is named only when they set CODEX_HOME: Codex refuses a CODEX_HOME
        that doesn't exist, but makes its default ~/.codex itself, so a Codex never signed in reads as signed out."""
        base = {k: v for k, v in system_env.allowed().items() if k.upper() not in network.PROXY_VARS}
        home = codex_home or (self.home() if os.path.isabs(os.environ.get("CODEX_HOME", "")) else None)
        return base | self.network_env()[0] | ({"CODEX_HOME": str(home)} if home else {})

    def home(self) -> Path:
        """The Codex folder the sessions use: the customer's own."""
        return own_home()

    def session_folder(self) -> Path | None:
        """Where harmonify's own Codex folder for the sessions that stay open is, or will be."""
        from harmonify.ai.codex import server

        return config.config_path() / server.FOLDER

    def homes(self) -> list[Path]:
        """Every Codex folder a session of this account may have run in: `home`, and the one of the sessions that
        stay open once it is there."""
        own = self.session_folder()
        return [self.home(), *([own] if own is not None and own.is_dir() else [])]

    def _skills_off(self, m: Migration | None) -> list[Path]:
        """`_skills` of the customer's Codex folder, and of the folder a session that stays open runs in,
        which may not be there yet: what it holds, and Codex's own `.system` skills by the path they get there, as
        Codex puts them in at its first start in a folder, after harmonify listed it."""
        home, own = self.home(), self.session_folder()
        skills = _skills(m, home)
        if own is not None:
            system = home / "skills" / ".system"
            skills += [own / p.relative_to(home) for p in skills if p.is_relative_to(system)]
            skills += _skill_files(own / "skills") if (own / "skills").is_dir() else []
        return list(dict.fromkeys(skills))

    def session_home(self) -> Path | None:
        """The Codex folder a session that stays open runs in: harmonify's own, holding only the customer's sign-in
        by a link (`codex app-server` can't leave their settings file and rules out as exec does). None when the
        sign-in can't be linked (the keychain, a key in the environment, Windows without the right to make links), or
        the customer keeps their own skills on, which are in their folder."""
        from harmonify.ai.codex import server

        lim = self.current
        if lim is None or lim.store != "file" or self.own_skills() or self.login_var(self.live().how):
            return None
        return server.home(self.home())

    def takes_messages(self, m: Migration) -> bool:
        """Only a Codex whose app-server harmonify ran (tested.SESSIONS), and never on a Windows without a process
        container: its route starts Codex's helper per `exec`."""
        return (backend.numbers(self.version() or "0") >= backend.numbers(tested.SESSIONS) and not sandbox.low_mode()
                and self.session_home() is not None)

    def talk(self, argv: list[str]) -> tuple[list[str], backend.Talk]:
        """The round's `command` as `codex app-server` with the same settings, in `session_home`: what exec took as
        arguments (the folder, the model, the prompt) goes in the session's first requests."""
        from harmonify.ai.codex import server

        home = self.session_home()
        if home is None:
            raise ValueError("Codex.takes_messages(m) comes before talk")
        for path in loads(home):  # nothing of anyone's settings there, every session
            files.remove_tree(home, str(path.relative_to(home)))
        at = argv.index("exec")
        rest, cwd, model = argv[at + 1:-1], "", ""
        kept: list[str] = []
        while rest:
            arg = rest.pop(0)
            if arg == "--cd":
                cwd = rest.pop(0)
            elif arg == "-m":
                model = rest.pop(0)
            elif arg not in ("--json", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules"):
                kept.append(arg)
        said = server.Server(argv[-1], model, cwd, self.version() or "")
        said.env = {"CODEX_HOME": str(home)}
        return [*argv[:at], "app-server", *kept], said

    def account_args(self, listed: dict[str, tuple[str, bool]]) -> list[str]:
        """The service the sessions go to, as exec arguments: OpenAI on the customer's sign-in, on Codex's fast
        service tier only when the customer turned on `gpt_fast` (off by default) and this Codex lists it (`listed`;
        its fast_mode feature is left as Codex sets it: ALLOWED)."""
        args = _c("model_provider", self.model_provider)
        if config.get("gpt_fast")[0] == "on":
            if fast_mode(listed):
                args += _c("service_tier", "fast")
            else:  # learned here: this Codex doesn't run it (fast_probe)
                config.set_value("gpt_fast", "off")
                LOG.warning("gpt_fast turned off: this Codex doesn't list its fast tier (fast_mode); the sessions "
                            "run on the default tier")
        return args

    def effort_args(self, effort: str) -> list[str]:
        return _c("model_reasoning_effort", effort)

    def network_env(self) -> tuple[dict[str, str], dict[str, str]]:
        """(Codex's process variables, the commands' `set` additions) from harmonify's network settings: the
        company proxy with its login only in Codex's own environment (the commands' table is on its command line;
        `hmfy build` reads the round's proxy file), the certificate bundle for Codex itself and, as a path, for the
        commands, once the settings folder exists (setup's AI step signs in with it, as Claude Code does)."""
        if self._network is not None:
            return self._network[0].copy(), self._network[1].copy()
        return self._read_network_env()

    def _read_network_env(self) -> tuple[dict[str, str], dict[str, str]]:
        codex_env: dict[str, str] = {}
        commands: dict[str, str] = {}
        if config.config_path().is_dir():  # the bundle lives there (trust.bundle), never in the tool folder
            from harmonify.system import trust

            bundle = str(trust.bundle())
            codex_env |= {"CODEX_CA_CERTIFICATE": bundle, "SSL_CERT_FILE": bundle}
            commands["NODE_EXTRA_CA_CERTS"] = bundle
        bypass = "127.0.0.1,localhost"  # always: nothing on this computer is reached through a proxy
        if isinstance(p := network.proxy(), network.Proxy):  # the login percent-encoded: Codex decodes it
            url = p.url(login=True)
            codex_env |= {"HTTPS_PROXY": url, "HTTP_PROXY": url}
            bypass += "," + network.no_proxy(p)
        codex_env["NO_PROXY"] = ",".join(dict.fromkeys(e for e in bypass.split(",") if e))
        return codex_env, commands

    def sign_in_env(self) -> dict[str, str]:
        """`codex login` trusts CODEX_CA_CERTIFICATE, then SSL_CERT_FILE, never NODE_EXTRA_CA_CERTS: both name
        harmonify's bundle (the company root behind an inspecting proxy), as for its rounds."""
        return {k: v for k, v in self.network_env()[0].items() if k in ("CODEX_CA_CERTIFICATE", "SSL_CERT_FILE")}

    def login(self) -> Login:
        """The live kind: `codex login status` with the round's environment before any login name is added
        (it ignores CODEX_API_KEY anyway), its words on stderr; neither stream is logged (the saved-key line holds a
        masked fragment of the key). CODEX_API_KEY's presence only, never its value."""
        for name in PROVIDER_VARS:
            if os.environ.get(name):
                raise config.ConfigError.keyed("ai.codex_provider_env", name=name)
        if (program := self.program()) is None:
            return Login(False)
        try:
            r = _run([*program_argv(program), "login", "status"], self._base_env(None))
        except subprocess.TimeoutExpired:
            raise _slow("codex login status") from None
        except OSError as e:
            raise config.ConfigError.keyed("ai.login_unrecognized", tool=self.tool, what=type(e).__name__,
                                           command=self.login_text) from None
        # Codex's own WARNING lines (e.g. about its helper binaries) come first: only the other lines say the state
        said = [ln.strip() for ln in (r.stderr + "\n" + r.stdout).splitlines()
                if ln.strip() and not ln.lstrip().startswith("WARNING")]
        key = bool(os.environ.get("CODEX_API_KEY"))
        if r.returncode == 0 and any("ChatGPT" in ln for ln in said):
            if key and self.key_chosen():  # both, and the customer chose the key: exec prefers it
                return Login(True, "api_key_env", source="env", name="CODEX_API_KEY", both=True)
            return Login(True, "subscription", both=key)  # the key stays out of the round
        saved = r.returncode == 0 and any("API key" in ln for ln in said)
        signed_out = r.returncode == 1 and any(ln.startswith("Not logged in") for ln in said)
        if (saved or signed_out) and key:
            return Login(True, "api_key_env", source="env", name="CODEX_API_KEY")
        if saved:
            return Login(True, "api_key", source="saved")
        if signed_out:
            return Login(False)
        raise config.ConfigError.keyed("ai.login_unrecognized", tool=self.tool,
                                       what=said[0][:200] if said else f"exit {r.returncode}", command=self.login_text)

    def login_var(self, kind: str) -> str:
        return "CODEX_API_KEY" if kind == "api_key_env" else ""

    def _base_env(self, m: Migration | None, kind: Kind = "migrate") -> dict[str, str]:
        """The round's environment without any login name: Codex's own on the customer's own folder, its temp
        folder the round's private one (off the shared /tmp, and on Windows off the user's %TEMP%)."""
        out = self.tool_env()
        if m is not None:
            temp = str(Path(*_temp(m, kind)))
            out |= {"TEMP": temp, "TMP": temp} if sys.platform == "win32" else {"TMPDIR": temp}
        # Harmonify's helper precedes main's PATH; Codex then adds its own bundled tools. Doctor and every pass
        # inherit the same command PATH, including the Windows MSYS exclusion.
        out["PATH"] = self._set_table(check_dir() if m is None else _round_folder(m, kind), kind).get("PATH", "")
        return out

    def env(self, m: Migration | None, kind: Kind = "migrate") -> dict[str, str]:
        return self._base_env(m, kind) | self.login_env(m)

    def command(self, m: Migration, model: str, effort: str, kind: Kind = "migrate", note: str = "",
                unit: str = "", prompt: str = "") -> list[str]:
        """The round: exec on the customer's sign-in, without their settings file, rules or project settings,
        with Codex's standard workspace sandbox and harmonify's add-ons worked out by prepare_round(m)."""
        lim, head = self._exec(m, model, effort, kind, unit)
        return [*head, *_c("web_search", "disabled" if kind == "build-fix" else self.web_search),
                # the build-fix agent: its own goal file, and no MCP server, harmonify's included
                *(_c("developer_instructions", instructions(BUILD_INSTRUCTIONS, m)) + _c(f"mcp_servers.{MCP}.enabled", False)
                  if kind == "build-fix" else []),
                *(_c("cli_auth_credentials_store", lim.store) if lim.store else []),
                backend.BUILD_PROMPT if kind == "build-fix" else backend.prompt(note, prompt)]

    def _exec(self, m: Migration, model: str, effort: str, kind: Kind,
              unit: str = "") -> tuple[Limits, list[str]]:
        """The add-ons prepare_round(m, kind) worked out, and the start of the session's exec they go in."""
        if (lim := self.current) is None:
            raise ValueError("Codex.prepare_round(m) comes before every round")
        self.reader.widened = ""  # this round's own
        self.reader.new_round()
        # no --ephemeral (with it Codex writes no rollout file): the rollout file, its own log of every request's
        # tokens, is what the counts come from (session_log); after_round moves it out of the customer's folder
        if kind not in lim.permissions:
            raise ValueError("Codex.prepare_round(m) must supply the round's permission profile")
        refuse_layers(kind, model)  # Model-specific managed Auto-review requirements apply to this exact session.
        policy = lim.permissions[kind]
        return lim, [*sandbox.launch(self.program(), _round_folder(m, kind), _state_dir(m, kind), policy),
                     "exec", "--json", "--skip-git-repo-check",
                     "--strict-config", "--ignore-user-config", "--ignore-rules", "--cd", str(_round_folder(m, kind)),
                     "-m", model, *sandbox.arguments(policy, kind), *_c("approval_policy", sandbox.APPROVAL_POLICY),
                     *_c("approvals_reviewer", "user"),
                     *self.effort_args(effort), *lim.args, *lim.set_args(kind, unit), *lim.exec_args]

    def check_commands(self, m: Migration, kind: Kind, env: dict[str, str]) -> None:
        """The shared post-write session hook, after agent_loop recreates temp and before it starts Codex."""
        lim = self.current
        if kind == "inventory" and (lim is None or kind not in lim.permissions):
            # Inspection and feature-list stand-ins may have no prepared native session.
            return
        if lim is None or kind not in lim.permissions:
            raise ValueError("Codex.prepare_round(m) comes before every session check")
        try:
            root = _round_folder(m, kind)
            sandbox.prepare(root, lim.sets[kind])
            if kind != "inventory":  # Inventory and inspection have no installed hmfy helper to check.
                sandbox.check_tools(self.program(), lim.permissions[kind], kind, root,
                                    _state_dir(m, kind), lim.sets[kind], env, m.data)
        except BaseException:
            self.current = None
            self._network = None
            raise

    # the session's rollout file (its own log of every request's tokens): read as it grows, then kept beside the stream
    log_name = "codex"

    def log_id(self, ev: dict) -> str:
        tid = ev.get("thread_id") if ev.get("type") == "thread.started" else None
        return tid if isinstance(tid, str) and UUID.fullmatch(tid) else ""

    def log_parser(self) -> session_log.CodexLog:
        return session_log.CodexLog()

    def log_file(self, session_id: str) -> Path | None:
        """<CODEX_HOME or ~/.codex>/sessions/YYYY/MM/DD/rollout-<time>-<thread id>.jsonl; None unless exactly one."""
        if not UUID.fullmatch(session_id):
            return None
        return session_log.one_log(p for home in self.homes()
                                   for p in (home / "sessions").glob(f"*/*/*/rollout-*-{session_id}.jsonl"))

    def left(self) -> dict[str, list[Path]]:
        """Every rollout file in one listing, by its thread id (beside it Codex keeps only an empty writer lock per
        session outside the migration's own state folder, deleted with it by after_round)."""
        found: dict[str, list[Path]] = {}
        for p in (p for home in self.homes() for p in (home / "sessions").glob("*/*/*/rollout-*.jsonl")):
            if hit := ROLLOUT.fullmatch(p.name):
                found.setdefault(hit[1], []).append(p)
        return found

    def inventory_command(self, m: Migration, model: str, effort: str, prompt: str, goal: str = "INVENTORY-GOAL.md",
                          answers: str = "answer.json", unit: str = "") -> list[str]:
        """The list pass after prepare_round(m, "inventory"): Codex's standard workspace-write in m.inventory,
        no network, no web search and no MCP server, its own instructions; it follows `goal` and
        writes its rows to `answers` (a file name or glob) in m.inventory."""
        lim, head = self._exec(m, model, effort, "inventory", unit)
        return [*head, *_c("web_search", "disabled"),
                *_c("developer_instructions", instructions(PASS_INSTRUCTIONS.format(goal=goal, answers=answers), m)),
                *_c(f"mcp_servers.{MCP}.enabled", False),
                *(_c("cli_auth_credentials_store", lim.store) if lim.store else []), prompt]

    def round_refusal(self) -> str:
        """The refusal text when the round's stream said a requirement made Codex fall back from what harmonify
        passed; "" otherwise."""
        if not self.reader.widened:
            return ""
        return t("ai.codex_needs_unsandboxed", where="requirements", what=self.reader.widened[:200])

    def round_failure(self) -> str:
        """The ending text when the round's stream holds an error item of Codex's and every command the agent ran
        failed without running (no exit code): Codex itself couldn't run them, so another round would only do the
        same; "" otherwise (a round without commands too). It quotes the last error item other than the transport
        notice, when there is one."""
        from harmonify import masking

        r = self.reader
        if not r.errors or not r.ran or any(r.ran):
            return ""
        said = next((e for e in reversed(r.errors) if not TRANSPORT.search(e)), r.errors[-1])
        return t("ai.codex_tools_failed", said=masking.active().text(said)[:200], tested=tested.NEWEST)

    def events(self, line: str) -> list[Event]:
        return self.reader.parse(line)

    def api_url(self, login: str) -> str:
        return "https://api.openai.com" if login in backend.KEY_KINDS else "https://chatgpt.com"

    def login_command(self, device: bool = False) -> list[str]:
        return [*program_argv(self.program()), "login", *(["--device-auth"] if device else [])]

    def update_command(self) -> str:
        return "codex update"

    def managed(self) -> list[str]:
        """Company-managed Codex settings on this computer, by existence only; macOS: an MDM profile's too."""
        files = [p for paths in layer_paths().values() for p in paths]
        return [str(p) for p in files + (_mac_profiles() if sys.platform == "darwin" else []) if os.path.lexists(p)]

    def after_round(self, m: Migration, started: Started | None, stream: Path, kind: Kind = "migrate",
                    code: int | str | None = None) -> None:
        """Empties the ended process's own state folder (`kind`'s, never the other session's beside it): Codex fills
        its new state database with the customer's own past sessions; history "none" keeps the rest. Then the
        session's counts read to its rollout file's end, and the file moved beside the stream. `code`: the exit code
        when Codex exited by itself, else harmonify's word. A second call for the same round does nothing more."""
        self._network = None
        if sys.platform == "win32":
            from harmonify.ai.codex import older_windows

            older_windows.stop(_state_dir(m, kind))
        _clear_logged(_state_dir(m, kind))
        rollout, tid = self.end_counting(code), session_log.first_id(stream, self.log_id)
        if rollout is None and tid:  # not counted: still moved out
            rollout = self.log_file(tid)
        if rollout is not None:  # out of the customer's folder, beside the stream
            session_log.keep(rollout, m, stream, self.log_name)
        if UUID.fullmatch(tid):  # the empty writer lock Codex leaves for a kept session, by its exact id; the
            # customer's own Codex folder may be a link itself (into a dotfiles folder): never one beneath it
            for home in self.homes():
                files.unlink_beneath(Path(os.path.realpath(home)), f"thread-writer-locks/{tid}.lock")

    def fix(self, text: str) -> str:
        return errors.fix(text)

    def installer(self) -> list[str]:
        if sys.platform == "win32":
            return [host.powershell(), "-NoProfile", "-ExecutionPolicy", "ByPass", "-Command",
                    "irm https://chatgpt.com/codex/install.ps1 | iex"]
        return ["sh", "-c", "curl -fsSL https://chatgpt.com/codex/install.sh | sh"]

    def models(self) -> tuple[list[Model], str]:
        """Codex's own list: `codex debug models` (fresh from OpenAI for the signed-in plan), else `--bundled` (the
        one Codex shipped with, offline), else the last fresh one harmonify kept (MODELS_FILE). Signed out, the first
        quietly gives the bundled list: only a list that differs from it counts as fresh. No session starts."""
        if (program := self.program()) is not None:
            live, bundled = ([] if r is None or r.returncode else parse_models(r.stdout, self.efforts)
                             for r in (self._debug_models(program, extra) for extra in ((), ("--bundled",))))
            if live and {(m.name, m.efforts) for m in live} != {(m.name, m.efforts) for m in bundled}:
                _keep_models(live)
                return live, t("config.models.codex_live")
            if bundled:
                return bundled, t("config.models.codex_bundled")
        try:
            kept = config._load(config.config_file().parent / MODELS_FILE)
        except config.ConfigError:
            kept = {}
        found = parse_models(json.dumps(kept), self.efforts, saved=True)
        day = kept.get("date")
        if found and isinstance(day, str):
            return found, t("config.models.codex_saved", date=day)
        return [], t("config.models.codex_none")

    def _debug_models(self, program: Path, extra: tuple[str, ...]) -> subprocess.CompletedProcess[str] | None:
        try:
            return _run([*program_argv(program), "debug", "models", *extra], self.tool_env())
        except (OSError, subprocess.TimeoutExpired):
            return None

    def build(self, m: Migration | None, kind: Kind = "migrate") -> Limits:
        """The add-ons' arguments for migration `m` (None: doctor's form), no checks: the listed DENY
        features off, no project root, the commands' inherited environment and private changes, harmonify's own
        instructions, its MCP server, every other MCP server and every skill off, and harmonify's log and state
        folders (inventory-codex for the inventory pass, which runs beside a round)."""
        program = self.program()
        if program is None:
            raise config.ConfigError.keyed("ai.missing", tool=self.tool)
        config.config_dir()  # the settings folder first, made private and marked
        home = empty_home()
        listed = features_list(program, self.tool_env(home))
        # not a removed one, nor a deprecated one already off (turning it off again only adds a deprecation notice to
        # every round)
        off = disabled_features(listed)
        args = [a for n in off for a in ("--disable", n)]
        args += _c("project_root_markers", [])
        # never a login shell: the customer's ~/.zshrc, ~/.profile or PowerShell profile would put their exported
        # keys back into every command despite the one `set` table
        args += _c("allow_login_shell", False)
        exec_args = [a for k, v in RUN_SETTINGS.items() for a in _c(k, v)] + self.account_args(listed)
        exec_args += _c("developer_instructions", instructions(INSTRUCTIONS, m))
        # on: the customer's skills ride along in the rounds, never in the inventory's pass (as under Claude)
        if (kind == "inventory" or not self.own_skills()) and (skills := self._skills_off(m)):
            exec_args += _c("skills.config", [{"path": str(p), "enabled": False} for p in skills])
        for server in self._mcp_names(program, home):
            exec_args += _c(f"mcp_servers.{server}.enabled", False)
        exec_args += _c(f"mcp_servers.{MCP}", {"url": _hulistmi(), "required": False})
        kinds: tuple[Kind, ...] = ("migrate", "build-fix", "inventory")
        # Codex's host process alone uses these folders. Create both before the shared helper collects denies,
        # including on the first round; clear only this process's state, never the inventory running beside it.
        for folder in dict.fromkeys(_state_dir(m, k) for k in kinds):
            config.private_dir(folder, own=True, refuse_link=True)
        state = _state_dir(m, kind)
        _clear_logged(state)  # what a killed process left
        exec_args += _c("log_dir", str(state / "log")) + _c("sqlite_home", str(state))
        sets = {k: self._set_table(check_dir() if m is None else _round_folder(m, k), k,
                                   data=None if m is None else m.data) for k in kinds}
        permissions = {k: sandbox.profile(m, k, program, check_dir() if m is None else _round_folder(m, k),
                                          self.checking) for k in kinds}
        return Limits(args, exec_args, sets, off=frozenset(off), permissions=permissions)

    def _set_table(self, folder: Path, kind: Kind, temp: Path | None = None, *, data: Path | None = None) -> dict[str, str]:
        """Main's allowed environment, filtered by box.like_main and the written Codex exclusions, with private
        home/temp overlaid. hmfy/build-fix also get their pinned values file; inventory
        and inspection have no agent helper. command_environment emits changes and inherits Codex's actual PATH,
        including its bundled tools. The direct no-model checks start from this same table. `temp`: otherwise
        `folder`'s .harmonify/tmp. No proxy login or secret value belongs on Codex's command line."""
        temp = temp or folder / ".harmonify" / "tmp"
        out = {k: v for k, v in box.like_main(system_env.allowed(), {}).items() if k.upper() not in COMMAND_EXCLUDES}
        if sys.platform == "win32":
            # MSYS/Cygwin can't create their startup objects in Codex's MXC mode either.
            out["PATH"] = box.without_msys(out.get("PATH", ""))
        if sys.platform != "win32":
            out["HOME"] = str(folder / ".harmonify/home")
        # MXC derives its package TEMP from LOCALAPPDATA. Keep Windows' real home/app-data values so Node and
        # Java name the package folder MXC actually created, rather than an invented path under the workspace.
        # Keep shell startup files and writable tool caches in the round; the sandbox keeps its standard
        # filesystem/temp rules. Windows TEMP/TMP are host setup only: Codex supplies command temp itself.
        if sys.platform == "win32":
            out |= {"TEMP": str(temp), "TMP": str(temp)}
        else:
            out |= {"TMPDIR": str(temp), "TMP": str(temp), "TEMP": str(temp), "TMPPREFIX": str(temp / "zsh"),
                    "ZDOTDIR": str(temp / "no-startup-files")}
        out["HARMONIFY_CONFIG_DIR"] = str(config.config_path())
        out = out if kind == "inventory" else system_env.agent_env(out, folder.parent if data is None else data, kind)
        return out

    def _mcp_names(self, program: Path, home: Path) -> list[str]:
        """The MCP servers a round would load beside harmonify's: the system and managed layers', listed with the
        empty home (exec ignores the customer's own settings file; disabling a name exec doesn't define breaks the
        call)."""
        try:
            r = _run([*program_argv(program), "mcp", "list", "--json"], self.tool_env(home), cwd=check_dir())
            data = json.loads(r.stdout)
            names = [str(s["name"]) for s in data] if isinstance(data, list) else None
        except subprocess.TimeoutExpired:
            raise _slow("codex mcp list --json") from None
        except (OSError, ValueError, KeyError, TypeError):
            names = None
        if names is None or not all(re.fullmatch(r"[A-Za-z0-9_-]+", n) for n in names):
            raise _cant("codex mcp list --json")
        return names

    def checks(self, m: Migration | None, kind: Kind = "migrate") -> Limits:
        """The add-ons, then the checks a round needs (doctor and `config ai gpt` run them too): the login's
        refusals (and, for a migration, the kind its run started with), the company layers', then the doctor
        read. A refusal or "can't check" raises its keyed
        ConfigError and nothing runs."""
        lim = self.build(m, kind)
        # a provider variable, or a login harmonify can't place, refuses here too
        self.login_unchanged(m) if m is not None else self.live(fresh=True)
        lim.loosened = refuse_layers(kind)
        lim.store = self.doctor_read(lim, m, kind)
        if lim.loosened:
            LOG.warning(f"Codex settings loosen harmonify's limits, going on: {'; '.join(lim.loosened)}")
        return lim

    def doctor_read(self, lim: Limits, m: Migration | None, kind: Kind = "migrate") -> str:
        """`codex doctor --json` with the round's own home, login and add-ons, its JSON whatever the exit code (it is
        1 without a login): the credential store the round passes (its settings file is ignored), the provider, and
        the features still on, which must be none the round turns off (a company layer keeps it on). A feature the
        customer's settings turn off is no refusal: the round ignores that file. A feature still on is added to
        `lim.loosened` for a warning. `kind`'s session: its sandbox, its table and its own temp folder (an
        inventory pass's checks clean only its own, never the round's in work/). Returns the store."""
        argv = [*program_argv(self.program()), "doctor", "--json", *sandbox.arguments(lim.permissions[kind], kind),
                *_c("approval_policy", sandbox.APPROVAL_POLICY), *_c("approvals_reviewer", "user"),
                *lim.args, *lim.set_args(kind), *lim.exec_args,
                *_c("web_search", self.web_search if kind == "migrate" else "disabled")]
        if m is not None:  # the round's temp folder Codex is given: there before Codex may write in it. Never through
            # a link the agent left at .harmonify or tmp: removed itself (its target untouched), as before each round
            files.remove_tree(*(temp := _temp(m, kind)))
            files.make_beneath(*temp)
        try:
            r = _run(argv, self.env(m, kind), cwd=check_dir(), timeout=DOCTOR_TIMEOUT)
            checks = json.loads(r.stdout)["checks"]
            load = checks["config.load"]
            status, details = load["status"], load["details"]
        except subprocess.TimeoutExpired:
            raise _slow("codex doctor --json", DOCTOR_TIMEOUT) from None
        except (OSError, ValueError, KeyError, TypeError):
            raise _cant("codex doctor --json") from None
        finally:
            _clear_logged(_state_dir(m, kind))
        if m is not None:  # the inventory pass's temp folder is in its state folder: the clear just removed it
            files.make_beneath(*_temp(m, kind))
        if not isinstance(details, dict) or status not in ("ok", "warning"):
            raise _cant("codex doctor --json")
        if warning := str(details.get("startup warning") or ""):  # a requirement's fallback, a bundle not fetched
            raise _cant(warning[:300])
        if status != "ok":
            raise _cant("codex doctor --json: config.load")
        enabled = {f.strip() for f in str(details.get("enabled feature flags") or "").split(",") if f.strip()}
        # warned and the run goes on; a feature a settings file named above is named once
        extra = sorted(enabled & lim.off)
        lim.loosened += [f"features.{n} = true" for n in extra if not any(f"features.{n} " in w for w in lim.loosened)]
        provider = details.get("model provider")
        if not isinstance(provider, str) or not provider:
            raise _cant("codex doctor --json: model provider")
        if provider.lower() != self.model_provider:
            raise config.ConfigError.keyed("ai.codex_provider", provider=provider)
        store = _detail(checks, "auth storage mode")
        if not store:  # never an empty store argument
            raise _cant("codex doctor --json: auth storage mode")
        if store.lower() == "ephemeral":
            raise config.ConfigError.keyed("ai.codex_store_ephemeral")
        return store.lower()

    def prepare_round(self, m: Migration, kind: Kind = "migrate") -> None:
        """Before every round: the add-ons and checks for `m`, kept for the round's command, then the round's
        private proxy file (`hmfy build` reads it: the commands' table holds no proxy). An inventory pass runs no
        hmfy: it leaves the round's proxy file alone."""
        self.current = None
        self._network = None
        try:
            config.config_dir()
            # Resolve certificates and proxy once for this session's host and command environments. Every new
            # session refreshes them; login, company policy, doctor and containment results are never cached.
            self._network = self.network_env()
            lim = self.checks(m, kind)
            sandbox.check(self.program(), lim.permissions[kind], kind, _round_folder(m, kind),
                          _state_dir(m, kind), lim.sets[kind], self.env(m, kind), None if m is None else m.data)
            if kind != "inventory":
                write_proxy_file(m, self._network[1])
            self.current = lim
        except BaseException:
            self._network = None
            raise

def _state_dir(m: Migration | None, kind: Kind) -> Path:
    """Codex's state and log folder (sqlite_home) for `kind`'s process: the doctor's form's in the settings folder, the
    feature list pass's own (it runs beside a round), else the rounds' (migrate and build-fix never run together)."""
    if m is None:
        return check_dir() / "state"
    return m.data / INVENTORY_STATE if kind == "inventory" else m.data / "codex"


def clear_state(folder: Path) -> None:
    """Deletes everything in `folder` but `log` and `proxy.env`, never through a link: a link inside is unlinked, its
    target untouched; `folder` itself a link raises OSError and nothing is touched. Missing: nothing to do."""
    if not os.path.lexists(folder):
        return
    if files.is_link(folder):
        raise OSError(f"the Codex state folder is a link: {folder}")
    with os.scandir(folder) as entries:
        names = [e.name for e in entries if e.name not in ("log", "proxy.env")]
    for name in names:
        files.remove_tree(folder, name)


def _clear_logged(folder: Path) -> None:
    """clear_state, a failure only warned: it never fails a round, a doctor read or a run."""
    try:
        clear_state(folder)
    except OSError as e:
        LOG.warning(f"emptying the Codex state folder {folder} failed: {e!r}")


def sweep_states(folders: Iterable[Path], own: Path) -> None:
    """At a run's start, before any Codex process: empties the Codex state folders a killed process left, the run's
    own migration's (`own`, under the caller's run lock) and the other migrations' in `folders`, each of those under
    its run lock taken without a wait (a running migration, or one that can't be locked, is skipped). Never the
    settings folder's doctor state: it is shared with no lock, and the doctor's own build empties it."""
    from harmonify.migration import layout

    _clear_migration(layout.Migration(own))
    mine = os.path.realpath(own)
    for folder in folders:
        if os.path.realpath(folder) == mine:
            continue
        m = layout.Migration(folder)
        try:
            with layout.take_run_lock(m, "codex clean-up", wait=0):
                _clear_migration(m)
        except (SystemExit, OSError):  # its run lock busy, the migration gone, or its lock file unreadable
            continue


def _clear_migration(m: Migration) -> None:
    """`m`'s codex and inventory-codex folders emptied; none when its harmonify-data is a link or no folder (never a
    link target's)."""
    if files.is_link(m.data) or not m.data.is_dir():
        return
    kinds: tuple[Kind, ...] = ("migrate", "inventory")
    for kind in kinds:
        _clear_logged(_state_dir(m, kind))


def _round_folder(m: Migration | None, kind: Kind) -> Path:
    """The session's folder; without a migration (a custom service's test) harmonify's own check folder."""
    if m is None:
        return check_dir()
    return {"build-fix": m.build_copy, "inventory": m.inventory}.get(kind, m.work)


def _temp(m: Migration, kind: Kind) -> tuple[Path, str]:
    """The round's own temp folder as (root, relative path): its folder's .harmonify/tmp; the inventory pass's beside
    its Codex state (INVENTORY_STATE), outside the only folder the pass may write."""
    return (m.data, f"{INVENTORY_STATE}/tmp") if kind == "inventory" else (_round_folder(m, kind), ".harmonify/tmp")


def write_proxy_file(m: Migration, certificates: dict[str, str]) -> None:
    """The proxy harmonify resolved (`network.tool_env()`: the uppercase names with the login, and the certificate
    bundle) in the round's private proxy file, mode 600 in a private folder; deleted when there is no proxy. Its login
    joins the active mask each time it is written."""
    from harmonify import masking

    path = proxy_file(m)
    values = certificates | network.proxy_env()
    if "HTTPS_PROXY" not in values:
        files.unlink_beneath(m.data, path.relative_to(m.data))  # never through a folder put in harmonify-data/'s place
        return
    if (pair := network.secrets()) is not None:
        masking.active().pair(*pair, "secret.what.proxy", "proxy")
    config.private_dir(path.parent, own=True)
    files.atomic_write(path, json.dumps(values).encode(), mode=0o600, prefix=".proxy-")

