"""Claude Code as a migration's AI tool (`claude -p`, stream-json), with its native files beside it: settings.json and
mcp.json (only these: nothing from the user's or the work folder's), errors.py (its own error words) and tested.py
(the oldest version harmonify runs). The user's own Claude Code login and config folder are used; only the
environment becomes the allowed list."""

from __future__ import annotations

import contextlib
import http
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from concurrent.futures import Future
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from harmonify import config, signing
from harmonify.ai import backend, session_log
from harmonify.ai.backend import (
    AccountError, Background, Block, Ended, Event, Kind, Login, Model, RateLimit, Retry, ServiceError, Started, Stderr,
    Talk, Tokens, ToolResult, ToolUse,
)
from harmonify.ai.claude_code import errors, tested
from harmonify.messages import t
from harmonify.migration import log
from harmonify.system import env as system_env
from harmonify.system import box, files, git, host, network
from harmonify.system.box import launcher

if TYPE_CHECKING:
    from harmonify.migration.layout import Migration

HERE = Path(__file__).parent
TIMEOUT = 10  # `claude --version` and `claude auth status`
CHECK_TIMEOUT = 180  # check_box's whole Claude Code run: a cold start on a busy Windows takes long
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TODO = re.compile(rf"({UUID.pattern})(?:-agent-.+)?\.json")  # todos/<session id>-agent-<agent id>.json
PID = re.compile(r"([0-9]+)\.json")  # sessions/<pid>.json (its sessionId inside), with sessions/<pid>.<hash>.key
TOKENS = ("inputTokens", "cacheCreationInputTokens", "cacheReadInputTokens", "outputTokens")
# a tool call's input is the model's answer too: a long Write streams for minutes
BLOCKS: dict[object, Literal["thinking", "answer"]] = {"thinking": "thinking", "redacted_thinking": "thinking",
                                                    "text": "answer", "tool_use": "answer"}
PATH_KEYS = {"Read": "file_path", "Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path",
             "NotebookEdit": "notebook_path", "Grep": "path", "Glob": "path"}
# Claude Code's words when it refuses a tool use (its permission check, before the tool runs)
DENIED = re.compile(r"\APermission to use .*? has been denied|\AClaude requested permissions to .*?, but you "
                    r"haven't granted it yet", re.S)
# no memory and no CLAUDE.md files of the user's; the version doctor checked is the one every round runs.
# Not CLAUDE_CODE_SUBPROCESS_ENV_SCRUB: it turns --permission-mode dontAsk into default (2.1.319 says so on stderr).
# harmonify's box gives a command only the policy's environment; Claude Code's own sandbox unsets the login variables
# (sandbox_settings: credentials)
ISOLATION = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "DISABLE_AUTOUPDATER": "1"}
# the round's commands run in Claude Code's own sandbox on Linux and macOS, with harmonify's rules in the round's
# settings (sandbox_settings); in harmonify's own box on Windows
OWN_SANDBOX = sys.platform != "win32"
# Claude Code's words when its sandbox couldn't start: at the first command (a later failure: it refuses every command
# and the session goes on, measured on 2.1.319) or before the session (failIfUnavailable)
SANDBOX_FAILED = re.compile(r"\A\s*(?:Exit code \d+\s+)?(?:sandbox-exec: sandbox_apply: |Sandbox is required but failed "
                            r"to initialize)|sandbox required but unavailable", re.I)
# the customer's variables that point Claude Code at another login or service: present, the run is refused;
# any CLAUDE_CODE_USE_* too
PROVIDER_VARS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")
# the authMethods of a first-party status an environment key may bill (step 2 of the login rule)
KEY_METHODS = ("api_key", "api_key_helper", "none")
MANAGED = ("managed-settings.json", "managed-settings.d", "managed-mcp.json")
MAC_MANAGED = Path("/Library/Managed Preferences")  # Claude Code reads its MDM domain from both places there
MAC_DOMAIN = "com.anthropic.claudecode"
LOG = log.logger("loop")
# check_commands: each round kind's real call of its tool and what its answer holds. hmfy's is forwarded through the
# mailbox (the values file, a request and its reply all used); harmonify-build's lists its scratch folder, just emptied
COMMANDS_CHECK = {"migrate": ("hmfy features", " rows: "), "build-fix": ("harmonify-build files .harmonify/tmp", "")}


def managed_dir() -> Path:
    """Claude Code's system folder of managed settings files, per OS (its managed settings docs)."""
    if sys.platform == "win32":
        return Path(r"C:\Program Files\ClaudeCode")
    return Path("/Library/Application Support/ClaudeCode" if sys.platform == "darwin" else "/etc/claude-code")


def _powershell() -> bool:
    """Whether this Windows's rounds and inventory passes run their commands through Claude Code's PowerShell tool in
    Windows' process container (claude_windows.powershell)."""
    if sys.platform != "win32":
        return False
    from harmonify.system.box import claude_windows

    return claude_windows.powershell()


def own_home() -> Path:
    """The customer's own Claude Code folder: CLAUDE_CONFIG_DIR when it is absolute, else ~/.claude."""
    value = os.environ.get("CLAUDE_CONFIG_DIR", "")
    return Path(value) if os.path.isabs(value) else Path.home() / ".claude"


def _is_link(p: Path) -> bool:
    return p.is_symlink() or p.is_junction()


def own_skills_plugin() -> Path | None:
    """The plugin folder a round loads with --plugin-dir when the customer keeps their own skills on: its
    skills/ is their Claude Code skills folder, so Claude Code loads those skills while their settings, hooks and
    plugins stay out (`--setting-sources ""`; checked with Claude Code 2.1.310: the skill launches, a user hook
    doesn't run). None when they have no skills folder.

    POSIX: a link to it. Windows: a copy made again each round. Windows 26H2 lets a standard user make a junction but
    not go through one (WinError 448, checked on Windows 11 26H2), so neither harmonify nor Claude Code could read a
    linked folder. Links inside it are left out of the copy, never copied as the file they point at (a link to a
    secret would become a plain file outside the round's deny rules); what Windows won't copy is left out and
    logged."""
    skills = own_home() / "skills"
    if not skills.is_dir():
        return None
    # refuse_link: own-skills swapped for a link would point the rmtree below elsewhere
    folder = config.private_dir(config.config_dir() / "own-skills", own=True, refuse_link=True)  # the plugin's name
    dest = folder / "skills"
    if sys.platform == "win32":
        # the last copy, read-only files and an older harmonify's junction too (removed as a link, never followed)
        def leave_out(folder: str, names: list[str]) -> list[str]:  # .git: a cloned skill's history
            links = [n for n in names if _is_link(Path(folder) / n)]
            if links:
                LOG.info("own skills: links left out of the Windows copy: %s", [str(Path(folder) / n) for n in links])
            return [*links, *(n for n in names if n == ".git")]

        try:
            files.remove_tree(dest)  # the last round's copy; a file still held past the retries fails as below
            shutil.copytree(skills, dest, ignore=leave_out)
        except shutil.Error as e:  # everything else is copied
            LOG.warning("own skills: left out what Windows wouldn't copy: %s", [str(src) for src, _, _ in e.args[0]])
        except OSError as e:  # the folder itself unreadable or the old copy held: the round runs without them, never fails on them
            LOG.warning("own skills: not copied: %s", e)
            return None
        return folder
    if os.path.realpath(dest) != os.path.realpath(skills):
        if os.path.lexists(dest):
            os.unlink(dest)
        dest.symlink_to(skills, target_is_directory=True)
    return folder


def rule_path(p: str | Path) -> str:
    """`p` as an absolute rule path: //home/a on POSIX; on Windows Claude Code matches paths in POSIX form, so
    C:\\Users\\a is //c/Users/a. normpath: a rule holding `..` (or `//` in front) would not match the real path, so a deny
    would silently not apply."""
    if sys.platform == "win32":
        return "/" + git.msys(p)
    return "//" + os.path.normpath(p).lstrip("/")


def rule_glob(p: str | Path) -> str:
    """`rule_path(p)` for a path config can't refuse (a file in the user's project): a character that would break or
    widen a rule becomes * (a wider deny)."""
    return "".join("*" if c in config.RULE_CHARS else c for c in rule_path(p))


def rule_flags(project: str, build_fix: bool = False, home: Path | None = None) -> tuple[list[str], list[str]]:
    """The machine-path permission rules (allow, deny) for a session whose Claude Code projects folder is the rule
    path `project`; settings.json holds only rules without machine paths. Absolute rule paths start with // (a
    single / is relative in Claude Code); config refuses both folders with a rule character in them. `build_fix`:
    the build-fix agent's session, which reads no SDK and never the Gradle and Android homes. `home`: the
    Claude Code folder the session uses (the customer's own by default)."""
    cfg, keys = (rule_path(p) for p in (config.config_dir(), signing.signing_dir()))
    allow = [] if build_fix else [f"Read({rule_path(config.harmonyos_tools_dir())}/sdk/**)"]
    # Claude Code saves a session's large outputs here and tells it to open them.
    allow.append(f"Read({project}/*/tool-results/**)")
    deny = ["Agent", "Task",  # no subagents
            # Claude Code itself would let it read this folder's whole projects entry (other sessions' transcripts)
            f"Read({project}/*.jsonl)", f"Read({project}/memory/**)", f"Read({project}/*/subagents/**)",
            f"Read({project}/*/workflows/**)",
            # narrow, not <cfg>/**: a later SDK under <cfg>/tools must stay readable
            # keys: the signing folder, %ProgramData%\Harmonify\signing on Windows (signing.signing_dir)
            f"Read({keys}/**)", f"Read({cfg}/config.json)", f"Read({cfg}/*.json)", f"Read({cfg}/locks/**)",
            *(f"Read(~/{f})" for f in (".claude/.credentials.json", ".claude.json", ".claude/history.jsonl",
                                       ".claude/tasks/**", ".claude/teams/**", ".claude/backups/**", ".ssh/**"))]
    if (home := home or own_home()) != Path.home() / ".claude":  # Claude Code's folder is elsewhere: its files too
        there = rule_path(home)
        deny += [f"Read({there}/{f})" for f in (".credentials.json", ".claude.json", "history.jsonl", "tasks/**",
                                                "teams/**", "backups/**")]
    if build_fix:
        from harmonify import toolchain

        tdir = rule_path(toolchain.tools_dir())
        deny += [f"Read({tdir}/{name}/**)" for name in (toolchain.GRADLE_ORIGINAL, toolchain.GRADLE_BOXED, "android-home")]
    return allow, deny


def account_temp() -> list[str]:
    """macOS: the account's own temp folder (/var/folders/…/T, by name and where /var leads), named at the round's
    start: mktemp and other programs make their files there whatever TMPDIR says, and Codex's sandbox writes it.
    None elsewhere, or when macOS names none."""
    if sys.platform != "darwin":
        return []
    try:
        folder = os.confstr(65537)  # _CS_DARWIN_USER_TEMP_DIR, as macrun's
    except (OSError, ValueError):
        return []
    return list(dict.fromkeys([folder.rstrip("/"), os.path.realpath(folder)])) if folder else []


CREDENTIALS = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN")  # Claude Code's own alone


def sandbox_settings(m: Migration, kind: Kind, check: bool = False) -> dict[str, object]:
    """Claude Code's own sandbox for every command of the round, as Codex's standard mode: it reads everything but
    box.SECRETS and harmonify's own folders (hmfy's values stay readable: Claude Code applies Read denials to commands
    too); writes the round's folder, the temp folders and the mailbox's requests/, never the original copy, the source
    copy or the records; no network, and it never starts without its sandbox. Unix sockets: refused on Linux (Claude
    Code can only allow all of them, and with them DNS lookups went out, measured); on macOS only in its temp folder."""
    folder = {"build-fix": m.build_copy, "inventory": m.inventory}.get(kind, m.work)
    mail = {"build-fix": [m.data / "relay-build/requests"], "inventory": []}.get(kind, [m.data / "relay/requests"])
    temps = ["/tmp", *(("/private/tmp",) if sys.platform == "darwin" else ())]
    own = [f"{d}/claude-{os.getuid()}" for d in temps] if sys.platform == "darwin" else []
    return {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
            # the round's rules allow every command, as Codex's; allowUnsandboxedCommands keeps each in here
            "autoAllowBashIfSandboxed": False,
            "filesystem": {"denyRead": [*map(str, box.secrets(keep=folder)), *map(str, box.private_to_harmonify(m.folder, kind, check))],
                           # Codex's three, for a migration under /tmp too
                           "denyWrite": [str(m.original), str(m.work / "source"), str(m.records),
                                         # build-fix-settings.json's own denies: a rule holding * names no path here
                                         *(str(m.build_copy / n) for n in ("BUILD-GOAL.md", ".harmonify")
                                           if kind == "build-fix")],
                           "allowWrite": [*map(str, mail), *temps, *account_temp()],
                           "allowRead": [] if kind == "inventory" else [str(system_env.agent_file(m.data, kind).parent)]},
            "network": {"allowedDomains": [], **({"allowUnixSockets": own} if own else {})},
            # the login variables (login_var's, and a custom service's key) unset for every command
            "credentials": {"envVars": [{"name": n, "mode": "deny"} for n in CREDENTIALS]}}


def own_sandbox(m: Migration, kind: Kind, home: Path | None = None, check: bool = False) -> dict[str, object] | None:
    """The round's sandbox_settings on Linux and macOS (None on Windows), Claude Code's projects folder made first:
    Claude Code 2.1.319's sandbox failed a session's first command when Claude Code made it meanwhile (bwrap:
    "Destination is not a file", measured with an empty Claude Code folder). The round's settings' folder too, so a
    first round's sandbox hides it (box.private_to_harmonify names only what is there)."""
    if not OWN_SANDBOX:
        return None
    config.private_dir(m.data / "claude", own=True)
    try:
        ((home or own_home()) / "projects").mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as e:  # Claude Code says what it can't do there itself
        LOG.warning(f"Claude Code's projects folder wasn't made: {e!r}")
    return sandbox_settings(m, kind, check)


def round_settings(folder: Path, base: str, allow: list[str], deny: list[str], cwd: Path,
                   sandbox: dict[str, object] | None = None) -> Path:
    """The round's own settings file: `base` (settings.json or build-fix-settings.json beside this file) with the
    round's machine-path rules added, written to `folder` (outside both agents' folders) and passed with --settings.
    Never on the command line: the build-fix rules for every hidden path went over Windows' 32,767-character limit
    (CreateProcessW) for about 20 Gradle modules, and the process list would show the paths. Claude Code merges these
    lists with no other file's (`--setting-sources ""`); a bare tool name denied here leaves its context as with
    --disallowedTools. A rule on ./ is written with `cwd`, the session's folder: Claude Code reads ./ against its
    current folder, which follows the AI's own `cd`. Parentheses stay as written (Claude Code reads them literally,
    and a * would let these allows reach look-alike folders); the other rule characters, which only a build copy's
    own folder names can hold, become * as in rule_glob. `sandbox`: Claude Code's own sandbox for the round's
    commands (sandbox_settings)."""
    data = json.loads((HERE / base).read_text(encoding="utf-8"))
    here = "".join("*" if c in config.RULE_CHARS and c not in "()" else c for c in rule_path(cwd))
    for side, more in (("allow", allow), ("deny", deny)):
        data["permissions"][side] = [re.sub(r"^(\w+)\(\./", lambda f: f"{f[1]}({here}/", r)
                                     for r in data["permissions"][side] + more]
    if sys.platform == "win32":  # the list pass runs commands only in a process container
        from harmonify.system.box import claude_windows

        kind = "build-fix" if "build-fix" in base else "inventory" if "inventory" in base else "migrate"
        if kind != "inventory" or claude_windows.powershell():
            data = claude_windows.settings(data, claude_windows.hook_url(kind))
    if sandbox is not None:
        data["sandbox"] = sandbox
    config.private_dir(folder, own=True)
    # through the pinned harmonify-data/, as the agent tool's values file: never through a link planted on the way
    files.replace_beneath(folder.parent, Path(folder.name) / base, json.dumps(data, indent=1).encode(), 0o600)
    return folder / base


def launcher_folder(m: Migration) -> Path:
    """Where a round's launcher lives. Refused when its path holds " -": Claude Code cuts the prefix at its last
    " -", and the rest would run outside the box."""
    folder = m.data / "claude"
    if sys.platform != "win32" and " -" in str(folder):  # Windows' prefix names no folder (claude_windows.prefix)
        raise config.ConfigError.keyed("config.claude_char", path=m.folder, char='" -"')
    return folder


def box_env(m: Migration, kind: Kind, main: dict[str, str] | None = None, check: bool = False) -> dict[str, str]:
    """Every Bash command of the round through harmonify's launcher, in the round's box (backend.round_box): the
    launcher's script and the box's policy, written beside the round's settings (outside every folder the box can
    write). Claude Code's own documented hook: "$1 contains the full shell invocation". `main`: the environment
    Claude Code gives each command (by default the round's own, ClaudeCode.env), which the box starts from."""
    folder = launcher_folder(m)  # checked before the round too (prepare_round): here it never runs outside the box
    config.private_dir(folder, own=True)
    if main is None:
        main = {k: v for k, v in ClaudeCode()._base_env(m, kind).items()
                if k not in ("CLAUDE_CODE_SHELL_PREFIX", launcher.VAR)}
    policy = backend.round_box(m, kind, main, check)
    files.replace_beneath(folder.parent, Path(folder.name) / f"box-{kind}.json", launcher.dump(policy), 0o600)
    env = {launcher.VAR: str(folder / f"box-{kind}.json")}
    if sys.platform == "win32":  # no shell in a Windows box: harmonify's hook and prefix (claude_windows), the box
        from harmonify.system.box import claude_windows, windows  # made here once for the round's commands

        files.replace_beneath(folder.parent, Path(folder.name) / f"box-{kind}.windows.json",
                              windows.prepare(policy, claude_windows.programs(kind), kind), 0o600)
        return env | {"CLAUDE_CODE_SHELL_PREFIX": claude_windows.prefix()}
    script = launcher.script(folder, policy, f"box-launch-{kind}")  # the box in the script: no Python per command
    return env | {"CLAUDE_CODE_SHELL_PREFIX": str(script)}


def build_fix_rules(project: str, copy: Path, hidden: list[str],
                    home: Path | None = None) -> tuple[list[str], list[str]]:
    """The build-fix agent's machine-path rules: every hidden path (withheld files, build output folders)
    denied for Read and Edit, beside rule_flags'."""
    allow, deny = rule_flags(project, build_fix=True, home=home)
    for rel in hidden:
        path = rule_glob(copy / rel)
        deny += [f"Read({path})", f"Edit({path})", f"Read({path}/**)", f"Edit({path}/**)"]
    if sys.platform == "win32":
        deny.append("PowerShell")
    return allow, deny


def session_rules(project: str, home: Path | None = None) -> tuple[list[str], list[str]]:
    allow, deny = rule_flags(project, home=home)
    if sys.platform == "win32":  # the agent's shell is Git Bash: Claude Code's PowerShell tool stays off
        deny.append("PowerShell")
    return allow, deny


def build_fix_command(program: str, model: str, effort: str, settings: Path,
                      prompt: str = backend.BUILD_PROMPT) -> list[str]:
    """The build-fix agent's session: its own settings file (Read and Edit in build-copy/, any command in
    the round's sandbox, no web, no sub-agents, build_fix_rules), no MCP server. The inventory's pass has the same shape
    with its own `prompt` and settings file."""
    return [program, "-p", prompt, "--model", model, "--effort", effort,
            "--output-format", "stream-json", "--verbose",  # the transcript stays on: session_command's note
            "--include-partial-messages",  # the screen says when a block starts and ends (ClaudeCode.saved)
            "--disable-slash-commands",  # none of the customer's skills or commands
            "--setting-sources", "", "--settings", str(settings),
            "--strict-mcp-config",  # and no --mcp-config: no MCP server at all
            "--permission-mode", "dontAsk"]


def session_command(program: str, model: str, effort: str, settings: Path, prompt: str = backend.PROMPT) -> list[str]:
    return [
        program, "-p", prompt, "--model", model, "--effort", effort,
        "--output-format", "stream-json", "--verbose",
        "--include-partial-messages",  # the screen says when a block starts and ends (ClaudeCode.saved)
        # no --no-session-persistence: the transcript is the session's token counts (session_log); after_round moves
        # it out of the customer's folder
        "--disable-slash-commands",  # none of the customer's skills or commands
        # only the agent's own settings (session_rules added) and MCP servers: nothing from the user's or the work
        # folder's
        "--setting-sources", "",
        "--settings", str(settings),
        "--mcp-config", str(HERE / "mcp.json"), "--strict-mcp-config",
        "--permission-mode", "dontAsk",
    ]


class ClaudeTalk(Talk):
    """Claude Code's stream-json input: one `user` line per message. A message carries its id as the line's `uuid`,
    which the line printed back (`isReplay`) names when the AI got it."""

    def __init__(self, prompt: str) -> None:
        super().__init__()
        self.prompt = prompt

    @staticmethod
    def _line(text: str, key: str = "") -> bytes:
        said = {"type": "user", **({"uuid": key} if key else {}), "message": {"role": "user", "content": text}}
        return (json.dumps(said) + "\n").encode()

    def start(self) -> bytes:
        return self._line(self.prompt)

    def say(self, key: str, text: str) -> bytes | None:
        if self.over:
            return None
        self.idle = False
        return self._line(text, key)

    def hear(self, line: str) -> bytes:
        try:
            ev = json.loads(line)
        except (ValueError, RecursionError):
            return b""
        if isinstance(ev, dict) and ev.get("type") == "user" and ev.get("isReplay") is True and ev.get("uuid"):
            self.read.append(str(ev["uuid"]))  # the prompt's own has an id no message was given
            self.idle = False  # one written as the turn ended starts the next turn
        elif isinstance(ev, dict) and ev.get("type") == "result":
            self.idle, self.over = True, self.over or ev.get("is_error") is True
        return b""


def projects_folder(work: Path, home: Path | None = None) -> str:
    """The rule path of Claude Code's projects folder for sessions in `work`."""
    return f"{rule_path((home or own_home()) / 'projects')}/{re.sub(r'[^A-Za-z0-9]', '-', str(work))}"


def arg(name: str, inp: dict) -> str:
    """The URL or path a tool use names; for a Glob, its pattern's fixed folder (an absolute one wins over `path`,
    a relative one is below it)."""
    if name == "WebFetch":
        return str(inp.get("url") or "")
    path = str(inp.get(PATH_KEYS.get(name, ""), "") or "")
    if name != "Glob":
        return path
    folder = os.path.dirname(re.split(r"[*?[{]", str(inp.get("pattern") or ""), maxsplit=1)[0])
    return folder if os.path.isabs(folder) or folder.startswith("~") else os.path.join(path, folder) if folder else path


def _text(content: object) -> str:
    if isinstance(content, list):
        return "".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
    return str(content or "")


def _num(v: object) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _phrase(status: object) -> str:
    """An HTTP status's phrase ("Too Many Requests"); "" for one HTTP doesn't name (Anthropic's 529)."""
    try:
        return http.HTTPStatus(status).phrase  # type: ignore[arg-type]
    except ValueError:
        return ""


def _time(v: object) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _words(text: str, named: bool = False) -> list[Event]:
    """The account errors Claude Code's own error words name (API-key mode's included); `named`: from an error
    message carrying its kind, else from a failed result's text."""
    api_key = ((errors.KEY_REFUSED_TEXT, "key-refused"), (errors.CREDIT_TEXT, "credit"),
               (errors.MODEL_TEXT, "model-unavailable"))
    found: list[Event] = [AccountError(kind, text, named=named)  # type: ignore[arg-type]
                          for pattern, kind in api_key if pattern.search(text)]
    if not named:  # a failed result's words: logged out, or a plan's limit (which yields to any kind named)
        found += [AccountError(kind, text, named=False)  # type: ignore[arg-type]
                  for pattern, kind in ((errors.LOGGED_OUT_TEXT, "logged-out"), (errors.LIMIT_TEXT, "plan-limit"))
                  if pattern.search(text)]
    return found


def _error(kind: str, said: str) -> list[Event]:
    """An assistant message's `error` kind (the Agent SDK's SDKAssistantMessageError) as events."""
    for kinds, account in ((errors.LOGGED_OUT, "logged-out"), (errors.PLAN, "plan-limit"),
                           (errors.USAGE, "usage-limit")):
        if kind in kinds:
            return [AccountError(account, said), *_words(said, named=True)]  # type: ignore[arg-type]
    busy = kind in errors.OVERLOADED or (kind in errors.SERVER and bool(errors.SERVER_TEXT.search(said)))
    return [ServiceError(busy, said), *_words(said, named=True)]


def _result(ev: dict) -> list[Event]:
    usage = ev.get("modelUsage") if isinstance(ev.get("modelUsage"), dict) else {}
    n = [sum(_num(u.get(k)) for u in usage.values() if isinstance(u, dict)) for k in TOKENS]
    failed = bool(ev.get("is_error"))
    text = " ".join(str(ev.get(k) or "") for k in ("result", "errors")).strip() if failed \
        else str(ev.get("result") or "")
    cost = ev.get("total_cost_usd")
    turns = ev.get("num_turns")
    ended = Ended(not failed, text, turns if isinstance(turns, int) and not isinstance(turns, bool) else None,
                  Tokens(*n), float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None)
    return [ended, *(_words(text) if failed else [])]


def _blocks(content: object) -> list[Event]:
    out: list[Event] = []
    for b in content if isinstance(content, list) else ():
        if not isinstance(b, dict):
            continue
        if b.get("type") == "tool_use":
            name, inp = str(b.get("name")), b.get("input") if isinstance(b.get("input"), dict) else {}
            where = arg(name, inp)
            shell = name in ("Bash", "PowerShell")  # PowerShell: every command on Windows (claude_windows.TOOL)
            out.append(ToolUse(str(b.get("id")), name, str(inp.get("command") or "") if shell else "",
                               (where,) if where else (), str(inp.get("query") or "")))
        elif b.get("type") == "tool_result":
            text, error = _text(b.get("content")), bool(b.get("is_error"))
            out.append(ToolResult(str(b.get("tool_use_id")), error, error and bool(DENIED.match(text)), text))
    return out


def _streamed(ev: object) -> list[Event]:
    """A partial message's event (--include-partial-messages): which block the model streams. A block's end names no
    kind: blocks stream one at a time."""
    ev = ev if isinstance(ev, dict) else {}
    if ev.get("type") == "content_block_start":
        block = ev.get("content_block") if isinstance(ev.get("content_block"), dict) else {}
        kind = BLOCKS.get(block.get("type"))
        return [Block(kind)] if kind else []
    return [Block(None)] if ev.get("type") == "content_block_stop" else []


def parse(line: str) -> list[Event]:
    """One line of a Claude Code stream as neutral events."""
    line = line.rstrip("\r\n")
    if not line.strip():
        return []
    try:
        ev = json.loads(line)
    except (ValueError, RecursionError):
        ev = None
    if not isinstance(ev, dict):  # Claude Code's own stderr (stderr=STDOUT)
        return [Stderr(line)]
    kind = ev.get("type")
    if kind == "system" and ev.get("subtype") == "init":
        sid, cwd = ev.get("session_id"), ev.get("cwd")
        return [Started(sid if isinstance(sid, str) else "", cwd if isinstance(cwd, str) else "",
                        f"Claude Code {ev.get('claude_code_version', '?')}, model {ev.get('model', '?')}")]
    if kind == "system" and ev.get("subtype") == "api_retry":
        status, error = ev.get("error_status"), ev.get("error")
        word = error if isinstance(error, str) and error != "unknown" else ""
        cause = f"{status} {_phrase(status) or word}".strip() if _num(status) else word
        return [Retry(f"{error} (attempt {ev.get('attempt')}/{ev.get('max_retries')})",
                      status is None or "no_response" in ev, _num(ev.get("attempt")) or None,
                      _num(ev.get("max_retries")) or None, cause, _num(status) or None)]
    if kind == "rate_limit_event":
        info = ev.get("rate_limit_info") if isinstance(ev.get("rate_limit_info"), dict) else {}
        # extra usage carried the round on: the user's own Claude setting, not a limit to wait out
        overage = info.get("isUsingOverage") is True or info.get("overageStatus") in ("allowed", "allowed_warning")
        return [RateLimit(info.get("status") == "rejected" and not overage, _time(info.get("resetsAt")),
                          f"{info.get('status', '?')} ({info.get('rateLimitType', '?')})")]
    if kind == "stream_event":
        return _streamed(ev.get("event"))
    if kind == "system" and ev.get("subtype") == "status":
        return [Block("compaction" if ev.get("status") == "compacting" else None)]
    if kind == "system" and ev.get("subtype") == "background_tasks_changed":
        return [Background(len(ev["tasks"]) if isinstance(ev.get("tasks"), list) else 0)]
    if kind == "result":
        return _result(ev)
    msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
    out: list[Event] = []
    if kind == "assistant" and isinstance(ev.get("error"), str):
        out += _error(ev["error"], " ".join(str(b.get("text", "")) for b in msg.get("content") or []
                                            if isinstance(b, dict)).strip()
                      if isinstance(msg.get("content"), list) else "")
    if kind in ("assistant", "user"):
        out += _blocks(msg.get("content"))
    return out


def _json_or_none(line: str) -> object:
    try:
        return json.loads(line)
    except ValueError:
        return None


def log_file(session_id: str, home: Path | None = None) -> Path | None:
    """Session `session_id`'s transcript in the Claude Code folder `home` (the customer's own by default): the one
    projects/*/<id>.jsonl; None when there is none, or more than one."""
    if not UUID.fullmatch(session_id):
        return None
    try:
        return session_log.one_log(((home or own_home()) / "projects").glob(f"*/{session_id}.jsonl"))
    except OSError:
        return None


def _names(folder: Path) -> list[str]:
    try:
        return os.listdir(folder)
    except OSError:  # none, or no folder
        return []


def left(home: Path | None = None) -> dict[str, list[Path]]:
    """Every session Claude Code still keeps anything for, in one listing by name (the entries `cleanup` deletes):
    its id, with its transcript's paths (projects/*/<id>.jsonl)."""
    home, found = home or own_home(), {}
    for d in _names(home / "projects"):
        for name in _names(home / "projects" / d):
            if UUID.fullmatch(sid := name.removesuffix(".jsonl")):
                found.setdefault(sid, []).extend([home / "projects" / d / name] if name != sid else [])
    for sub in ("session-env", "tasks", "file-history", "todos"):
        for name in _names(home / sub):
            if hit := (TODO.fullmatch(name) if sub == "todos" else UUID.fullmatch(name)):
                found.setdefault(hit[1] if sub == "todos" else name, [])
    for sid in _pid_files(home):
        found.setdefault(sid, [])
    return found


def _pid_files(home: Path) -> dict[str, list[Path]]:
    """The files of sessions/ by the session id they name: a hard-killed Claude Code leaves its <pid>.json and its
    <pid>.<hash>.key there. Named by pid, so matched only by the sessionId in the .json (never a link)."""
    if files.is_link(home / "sessions"):  # the tool's folder may be a link, never a folder beneath it
        return {}
    folder, names, found = home / "sessions", _names(home / "sessions"), {}
    for name in names:
        if not (hit := PID.fullmatch(name)) or files.is_link(path := folder / name):
            continue
        try:
            with open(path, "rb") as f:
                data = _json_or_none(f.read(1 << 16).decode("utf-8", "replace"))
        except OSError:
            continue
        if isinstance(data, dict) and isinstance(sid := data.get("sessionId"), str) and UUID.fullmatch(sid):
            found.setdefault(sid, []).extend(
                [path, *(folder / n for n in names if n.startswith(f"{hit[1]}.") and n.endswith(".key"))])
    return found


def _within(path: str, folder: str) -> bool:
    """`path` is `folder` or below it (Windows, macOS: in any case, as `cleanup`); a relative or other-drive one is not."""
    same = host.fold
    try:
        return os.path.commonpath([same(os.path.normpath(path)), same(folder)]) == same(folder)
    except ValueError:
        return False


def cleanup(m: Migration, session_id: str, cwd: str, stream: Path | None = None, home: Path | None = None) -> None:
    """Delete what Claude Code kept in its own folder (`home`; ~/.claude unless CLAUDE_CONFIG_DIR) for one finished session: only entries named
    by its id, then its projects folder if that is left empty (rmdir). Matched by id, never by path:
    the folder name for a path is lossy (work-a and work/a share one), so a folder can hold another
    path's sessions. `cwd` is the session's init cwd. On any doubt it deletes nothing and logs why. `stream`: the
    session's, beside which its transcript is kept (session_log.keep) instead of deleted."""
    if not UUID.fullmatch(session_id):
        return LOG.warning(f"cleanup: deleted nothing, no valid session id ({session_id!r})")
    same = host.fold  # Windows, macOS: a drive letter or folder in another case is the same folder
    # the agent's, the build-fix agent's or the feature list's folder; a saved stream's cwd may be masked (the account
    # name in C:\Users\<name>): each mask then stands for any text of the real folder
    from harmonify.masking import MASK

    shown = ".+".join(map(re.escape, same(cwd).split(MASK)))
    real = [f for f in (m.work, m.build_copy, m.inventory) if re.fullmatch(shown, same(str(f)), re.DOTALL)]
    if len(real) != 1:
        return LOG.warning(f"cleanup: deleted nothing, the session ran in {cwd!r}")
    cwd = str(real[0])
    sid = session_id
    found = _folders(sid, home)
    if len(found) > 1:
        return LOG.warning(f"cleanup: deleted nothing, {sid} is in {len(found)} projects folders")
    folder = found[0] if found else None
    if folder:
        if same(folder.name) != same(re.sub(r"[^A-Za-z0-9]", "-", cwd)):  # isalnum would pass non-ASCII
            return LOG.warning(f"cleanup: deleted nothing, {sid} is in {folder}, not this work folder's")
        transcript = folder / f"{sid}.jsonl"
        if os.path.lexists(transcript):
            text = transcript.read_text(encoding="utf-8", errors="replace")
            cwds = {e.get("cwd") for e in map(_json_or_none, text.splitlines())
                    if isinstance(e, dict) and "cwd" in e}
            if outside := sorted(str(c) for c in cwds if not _within(str(c), cwd)):  # the agent's `cd sub` is in
                return LOG.warning(f"cleanup: deleted nothing, {transcript} records cwd {outside}")
    if folder and stream is not None and (transcript := folder / f"{sid}.jsonl").is_file() \
            and not files.is_link(transcript):
        session_log.keep(transcript, m, stream, "claude")
    forget(sid, [folder] if folder else [], home)


def _folders(sid: str, home: Path | None = None) -> list[Path]:
    """The projects folders holding an entry named by session `sid` (never a link)."""
    projects = (home or own_home()) / "projects"
    return [d for d in (projects.iterdir() if projects.is_dir() else ())
            if d.is_dir() and not files.is_link(d)
            and (os.path.lexists(d / f"{sid}.jsonl") or os.path.lexists(d / sid))]


def forget(sid: str, folders: list[Path], home: Path | None = None) -> None:
    """Deletes what Claude Code keeps named by session `sid` (the entries `left` reports): its transcript and folder in
    each of the projects `folders` (one left empty goes too), its session-env, tasks and file-history entries and its
    todo lists."""
    if not UUID.fullmatch(sid):
        return
    home = home or own_home()
    real = Path(os.path.realpath(home))  # the tool's folder may be a link itself

    def linked(p: Path) -> bool:  # a folder beneath it that is a link (a dotfiles or synced one): the customer's, kept
        return any(files.is_link(home / a) for a in list(p.relative_to(home).parents)[:-1])

    folders = [f for f in folders if not linked(f / sid)]
    todos = [home / "todos" / n for n in _names(home / "todos") if (hit := TODO.fullmatch(n)) and hit[1] == sid]
    for p in [e for f in folders for e in (f / f"{sid}.jsonl", f / sid)] + [
            home / "session-env" / sid, home / "tasks" / sid, home / "file-history" / sid, *todos,
            *_pid_files(home).get(sid, [])]:
        if not linked(p):  # the session's own entry, a link itself unlinked; nothing behind a link on the way
            files.remove_tree(real, str(p.relative_to(home)))
    for folder in folders:
        with contextlib.suppress(OSError):  # the empty memory/ every session leaves; one with anything in it stays
            (folder / "memory").rmdir()
        if any(folder.iterdir()):
            LOG.info(f"cleanup: kept {folder}, it holds other entries")
        else:
            folder.rmdir()


def _run(argv: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                          errors="replace", timeout=TIMEOUT)


EFFORTS = ("low", "medium", "high", "xhigh", "max")


class ClaudeCode(backend.Backend):
    name, driver, tool, provider = "claude", "claude", "Claude Code", "Anthropic"
    oldest = tested.OLDEST
    efforts = EFFORTS
    aliases = ("opus", "sonnet", "haiku", "fable")
    login_text = "claude auth login"
    log_name = "claude"
    extra_deny: tuple[str, ...] = ()  # tools a migrate round's rules deny beside session_rules' (a custom service's)
    _in_round = False  # prepare_round is reading the status
    _unclear = False  # the last round's check met a status that couldn't start or wasn't JSON
    _route: Future[None] | None = None  # the round's route check (check_box), running until check_commands waits

    @property
    def sandboxed(self) -> bool:
        """Every Bash command runs in harmonify's box (CLAUDE_CODE_SHELL_PREFIX): device commands come as files."""
        return box.available("claude").ok

    def prepare_round(self, m: Migration, kind: Kind = "migrate") -> None:
        """The checks before a round or inventory pass (backend). A status that couldn't start or wasn't JSON (an
        update replacing `claude` mid-run) is waited out and checked again once, as a slow one is: a second one in a
        row ends the run. Windows: the sandbox route too, before every round that runs commands (check_box). It
        runs beside the login and version checks and the round's own preparation (its values, its phones), and
        check_commands waits for it, so a route that fails still ends the run before the AI runs anything."""
        self.route_checked()  # a round that ended before its commands' check: its route check done first
        if kind != "inventory":  # a round with commands: their launcher's path, refused before the round starts
            launcher_folder(m)
        if sys.platform == "win32" and (kind != "inventory" or _powershell()):
            import threading

            route: Future[None] = Future()

            def check() -> None:
                try:
                    route.set_result(self.check_box(kind))
                except BaseException as e:  # noqa: BLE001 - raised where check_commands waits for it
                    route.set_exception(e)

            self._route = route
            threading.Thread(target=check, daemon=True, name="claude-route-check").start()
        self._in_round = True
        try:
            super().prepare_round(m, kind)
        finally:
            self._in_round = False
        self._unclear = False

    def route_checked(self) -> None:
        """The route check prepare_round started, waited for; its refusal raised here, once."""
        if (route := self._route) is not None:
            self._route = None
            route.result()

    def check_box(self, kind: Kind = "migrate") -> None:
        """Whether the installed Claude Code still sends the agent's commands through harmonify's hook into the
        sandbox (system.box.claude_windows; proved on the version installed, never pinned): a
        Claude Code of its own folder runs a round of harmonify's Windows settings against a stand-in for the model on
        this computer (no sign-in, no tokens). One `ls` must come back from inside the box, one compound command must
        be refused; anything else stops the run, before the AI runs anything. With PowerShell: a listing
        must come back from the box's folder (Claude Code works in another), and a command the hook never answers must
        be refused (claude_windows.ENV); the inventory's pass's with its own settings, in a folder and box of its own
        (it runs beside a round)."""
        import secrets

        from harmonify.system.box import Policy, claude_windows, launcher, program_paths, windows

        key = "check-inventory" if kind == "inventory" else "check"
        folder = config.private_dir(config.config_dir() / f"box-{key}", own=True)
        for name in os.listdir(folder):  # the last check's: its Claude Code folder starts empty every time
            files.remove_tree(folder, name)
        work, home, tmp, session = (folder / n for n in ("work", "home", "tmp", "session"))
        for d in (work, home, tmp, session):
            d.mkdir()
        marker = f"harmonify-box-check-{secrets.token_hex(4)}.txt"
        (work / marker).write_bytes(b"")
        ps = claude_windows.powershell()  # Claude Code's PowerShell tool, every command in the box
        token = f"harmonify-unanswered-{secrets.token_hex(4)}"
        commands = [c.format(token=token) for c in claude_windows.CHECK_PS] if ps else claude_windows.CHECK
        policy = folder / "box.json"
        # its `ls` is harmonify's; PowerShell finds programs by the account's PATH and PATHEXT, as in a round's box
        box_ = Policy(ro=program_paths(), rw=(work,), cwd=work, env=system_env.allowed() if ps else {})
        policy.write_bytes(launcher.dump(box_))
        policy.with_suffix(".windows.json").write_bytes(windows.prepare(box_, claude_windows.programs("migrate"),
                                                                        key))
        settings = folder / "settings.json"  # a round's, with the Windows hook on whatever this OS (its tests)
        base = "inventory-settings.json" if kind == "inventory" else "settings.json"
        settings.write_text(json.dumps(claude_windows.settings(json.loads((HERE / base).read_text(
            encoding="utf-8")), claude_windows.hook_url(claude_windows.CHECK_KIND if ps else "migrate"))),
            encoding="utf-8")
        keep = {k: v for k, v in system_env.allowed().items() if k not in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")}
        env = system_env.agent_env(keep, work.parent, "migrate") | ISOLATION | {
            "CLAUDE_CONFIG_DIR": str(home), "HOME": str(home), "USERPROFILE": str(home),
            "APPDATA": str(home / "AppData/Roaming"), "LOCALAPPDATA": str(home / "AppData/Local"),
            "TEMP": str(tmp), "TMP": str(tmp), "TMPDIR": str(tmp), "CLAUDE_CODE_TMPDIR": str(tmp),
            "ANTHROPIC_API_KEY": "harmonify-check", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "NO_PROXY": "127.0.0.1,localhost", launcher.VAR: str(policy),
            "CLAUDE_CODE_SHELL_PREFIX": claude_windows.prefix()} | (claude_windows.ENV if ps else {})
        if sys.platform == "win32" and (shell := git.bash()) is not None:
            env["CLAUDE_CODE_GIT_BASH_PATH"] = str(shell)
        version = self.version() or "?"
        with claude_windows.Stub(commands, claude_windows.TOOL if ps else "Bash") as stub:
            argv = [str(self.program() or "claude"), "-p", "harmonify's sandbox check", "--model",
                    backend.DEFAULTS["claude"][0], "--output-format", "stream-json", "--verbose",
                    "--setting-sources", "", "--settings", str(settings), "--strict-mcp-config",
                    "--permission-mode", "dontAsk"]
            try:
                r = subprocess.run(argv, env=env | {"ANTHROPIC_BASE_URL": stub.url}, cwd=session if ps else work,
                                   stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                                   timeout=CHECK_TIMEOUT)
                said = r.stderr.strip()[-300:]
            except (OSError, subprocess.TimeoutExpired) as e:
                said = str(e)
            what = claude_windows.judged_ps(stub.results, marker, token) if ps else claude_windows.judged(
                stub.results, marker)
        if sys.platform == "win32":
            windows.end_services(key)  # the check's box; a round's prepared before it goes on
        if what:
            LOG.warning(f"sandbox check: {what}; Claude Code said: {said!r}")
            raise config.ConfigError.keyed("ai.claude_box_check", version=version, what=what)

    def check_commands(self, m: Migration, kind: Kind, env: dict[str, str]) -> None:
        """From inside the round's box, through the prefix Claude Code runs every Bash command with (the launcher),
        with the session's environment, in the agent's folder (backend): a file written and deleted in every folder the
        box may write and in the session's temp folders (Claude Code's own wrapper writes its cwd file there), every
        path it reads that exists here read, then one real call of the round's tool. A folder or file made or replaced
        after the box was prepared, and not usable in it, shows here, whichever it is. First, the route check
        prepare_round started (Windows)."""
        if kind == "inventory":
            return  # No helper or mailbox, and no extra session check on any OS.
        self.route_checked()
        if (prefix := env.get("CLAUDE_CODE_SHELL_PREFIX")) is None or kind not in COMMANDS_CHECK:
            return
        line, holds = COMMANDS_CHECK[kind]
        try:
            policy = launcher.load(Path(env[launcher.VAR]).read_bytes())
        except (KeyError, OSError, ValueError) as e:
            raise config.ConfigError.keyed("box.commands_failed", mechanism=box.available().mechanism, command=line,
                                           said=f"the round's sandbox settings can't be read ({type(e).__name__})")
        write = dict.fromkeys(map(str, (*policy.rw, *(env[k] for k in ("TMPDIR", "CLAUDE_CODE_TMPDIR") if k in env))))
        read = [str(p) for p in (*policy.ro, *policy.ro_inside_rw) if os.path.exists(p)]
        gaps: list[str] = []
        if sys.platform == "win32":  # no shell in a Windows box: the same file checks from a Python in it, then the
            from harmonify.system.box import claude_windows, windows  # tool as Claude Code calls it (prefix, hook)

            gaps = windows.probe(Path(env[launcher.VAR]), list(write), read)
            argv = claude_windows.called(prefix, line, kind)
        else:
            q = shlex.quote
            argv = [prefix, "\n".join([
                *(f'f={q(d)}/.harmonify-check-$$; {{ : > "$f" && rm -f "$f"; }} 2>/dev/null || '
                  f"printf \"can't write %s\\n\" {q(d)}" for d in write),
                *(f"if [ -d {q(p)} ]; then ls {q(p)}; else head -c 1 {q(p)}; fi >/dev/null 2>&1 || "
                  f"printf \"can't read %s\\n\" {q(p)}" for p in read),
                line])]
        try:
            # as a round's commands get it: without the login variables the sandbox unsets for them
            r = subprocess.run(argv, env={k: v for k, v in env.items() if k not in CREDENTIALS},
                               cwd=m.build_copy if kind == "build-fix" else m.work,
                               stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                               timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            said = "; ".join([*gaps, str(e)])
        else:
            gaps += [x for x in r.stdout.splitlines() if x.startswith(("can't write ", "can't read "))]
            if r.returncode == 0 and not gaps and holds in r.stdout:
                return
            said = "; ".join(gaps) or " ".join((r.stdout + r.stderr).split())[-300:] or f"exit {r.returncode}"
        raise config.ConfigError.keyed("box.commands_failed", mechanism=box.available().mechanism, command=line,
                                       said=said)

    def log_id(self, ev: dict) -> str:
        sid = ev.get("session_id") if ev.get("type") == "system" and ev.get("subtype") == "init" else None
        return sid if isinstance(sid, str) and UUID.fullmatch(sid) else ""

    def log_parser(self) -> session_log.ClaudeLog:
        return session_log.ClaudeLog()

    def home(self) -> Path:
        """The Claude Code folder the sessions use: the customer's own."""
        return own_home()

    def home_env(self) -> dict[str, str]:
        """What names `home` to Claude Code: the customer's own CLAUDE_CONFIG_DIR, when they set one."""
        return {"CLAUDE_CONFIG_DIR": v} if (v := os.environ.get("CLAUDE_CONFIG_DIR")) else {}

    def log_file(self, session_id: str) -> Path | None:
        return log_file(session_id, self.home())

    def left(self) -> dict[str, list[Path]]:
        return left(self.home())

    def forget(self, session_id: str, log: Path) -> None:
        if UUID.fullmatch(session_id):  # the kept transcript's projects folder too: emptied, it goes
            found = _folders(session_id, self.home())
            forget(session_id, found + ([log.parent] if log.parent not in found and not files.is_link(log.parent) else []),
                   self.home())

    def program(self) -> Path | None:
        """`claude` on PATH, then the native installer's place."""
        name = "claude.exe" if sys.platform == "win32" else "claude"
        if found := host.which(name):
            return found
        local = Path.home() / ".local/bin" / name
        return local if local.is_file() else None

    def version(self) -> str | None:
        """`claude --version`'s version ("2.1.309"), None when it can't be run or read."""
        if (program := self.program()) is None:
            return None
        try:
            out = _run([str(program), "--version"], system_env.allowed()).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        found = re.search(r"\d+\.\d+\.\d+", out)
        return found[0] if found else None

    def _status(self, env: dict[str, str], plain: bool = False) -> dict:
        """`claude [--setting-sources ""] auth status --json` with `env`, cwd in `<cfg>/claude-check/` (no project's
        settings): its JSON whatever the exit code (1 when signed out). Its email is never read out; not a JSON
        object: "can't check"."""
        program = self.program()
        cwd = config.private_dir(config.config_dir() / "claude-check", own=True)
        argv = [str(program), *([] if plain else ["--setting-sources", ""]), "auth", "status", "--json"]
        try:
            r = subprocess.run(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                               encoding="utf-8", errors="replace", timeout=TIMEOUT)
        except subprocess.TimeoutExpired:  # silence, never a refusal: a run waits as for the network
            raise config.ConfigError.keyed("ai.check_timeout", tool=self.tool, command="claude auth status",
                                           seconds=TIMEOUT) from None
        except OSError as e:
            raise self._unclear_status(type(e).__name__) from None
        data = _json_or_none(r.stdout)
        if not isinstance(data, dict):
            said = (r.stderr.strip() or r.stdout.strip()).splitlines()
            raise self._unclear_status(said[0][:200] if said else f"exit {r.returncode}")
        return data

    def _unclear_status(self, what: str) -> config.ConfigError:
        """A status that couldn't start or wasn't JSON: "can't check", except the first one in a row before a round,
        which waits as a slow answer does (prepare_round)."""
        if self._in_round and not self._unclear:
            self._unclear = True
            return config.ConfigError.keyed("ai.check_timeout", tool=self.tool, command="claude auth status",
                                            seconds=TIMEOUT)
        return self._unrecognized(what)

    def _unrecognized(self, what: str) -> config.ConfigError:
        return config.ConfigError.keyed("ai.login_unrecognized", tool=self.tool, what=what, command=self.login_text)

    def login(self) -> Login:
        """The live kind from what a round really uses (`--setting-sources ""`): (1) with ANTHROPIC_API_KEY
        removed and CLAUDE_CODE_OAUTH_TOKEN added when present, a stored subscription or the token; (2) else an
        environment key, only over a first-party status it would bill; (3) else the status as is: any other
        signed-in kind is a key kind. An unknown status is "can't check", never a subscription. Presence of the
        variables only, never their values."""
        for name in [*PROVIDER_VARS, *(n for n in os.environ if n.startswith("CLAUDE_CODE_USE_"))]:
            if os.environ.get(name):
                raise config.ConfigError.keyed("ai.claude_login_in_settings", what=name)
        if self.program() is None:
            return Login(False)
        config.config_dir()  # before the environment, which names harmonify's certificate bundle once it exists
        env = self._base_env(None)
        if token := os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
            env["CLAUDE_CODE_OAUTH_TOKEN"] = token
        s = self._status(env)
        method, signed_in = str(s.get("authMethod")), s.get("loggedIn") is True
        plan, org = str(s.get("subscriptionType") or ""), str(s.get("orgName") or "")
        key = bool(os.environ.get("ANTHROPIC_API_KEY"))
        subscription = signed_in and method in ("claude.ai", "oauth_token")
        # both: the key only when the customer chose it; -p always uses a present key over the subscription
        if subscription and not (key and self.key_chosen()):
            if method == "claude.ai":
                return Login(True, "subscription", plan, org, both=key)
            return Login(True, "token_env", plan, org, name="CLAUDE_CODE_OAUTH_TOKEN", both=key)
        if key:
            if s.get("apiProvider") != "firstParty" or not (subscription or method in KEY_METHODS):
                raise self._unrecognized(f"{s.get('apiProvider')}/{method}")  # the round wouldn't go where it bills
            # a managed env.ANTHROPIC_API_KEY reads the same as the process's: the status can't tell them apart
            managed = signed_in and method == "api_key" and s.get("apiKeySource") == "ANTHROPIC_API_KEY"
            return Login(True, "api_key_env", source="managed" if managed else "env", name="ANTHROPIC_API_KEY",
                         both=subscription)
        if signed_in and method == "api_key" and s.get("apiKeySource") == "/login managed key":
            return Login(True, "api_key", source="saved")
        if signed_in and method in ("api_key", "api_key_helper"):
            return Login(True, "api_key", source="managed")
        if s.get("loggedIn") is False:
            # a login set up in the customer's settings, which a round leaves out
            plain = self._status(env, plain=True)
            if plain.get("loggedIn") is True:
                raise config.ConfigError.keyed("ai.claude_login_in_settings",
                                               what=f"{plain.get('apiProvider')}/{plain.get('authMethod')}")
            return Login(False)
        raise self._unrecognized(f"{s.get('apiProvider')}/{method}")

    def login_var(self, kind: str) -> str:
        return {"api_key_env": "ANTHROPIC_API_KEY", "token_env": "CLAUDE_CODE_OAUTH_TOKEN"}.get(kind, "")

    def _base_env(self, m: Migration | None, kind: Kind = "migrate") -> dict[str, str]:
        # harmonify's proxy (uppercase only) and certificate bundle, which the agent's commands inherit
        env = network.child_env(system_env.allowed()) | self.home_env() | ISOLATION
        if sys.platform == "win32" and (shell := git.bash()) is not None:  # the agent's shell
            env["CLAUDE_CODE_GIT_BASH_PATH"] = str(shell)
        if m is not None:  # Claude Code's and the agent's commands' temp files: off the shared /tmp
            folder = {"build-fix": m.build_copy, "inventory": m.inventory}.get(kind, m.work)
            tmp = str(folder / ".harmonify/tmp")
            if kind != "inventory":  # the list pass has no agent tool
                env = system_env.agent_env(env, m.data, kind)  # `hmfy` / `harmonify-build` by name, and their values
            if not OWN_SANDBOX:
                env |= {"TMPDIR": tmp, "CLAUDE_CODE_TMPDIR": tmp}
            else:  # Claude Code's own temp folder in /tmp (/tmp/claude-<uid>), whatever TMPDIR the user has: its Linux
                # sandbox makes its sockets under TMPDIR and couldn't start in a deep one (paths too long, measured)
                env |= {"TMPDIR": "/tmp", "CLAUDE_CODE_TMPDIR": "/tmp"}
            # zsh runs ZDOTDIR's .zshenv for every command, exports included: a folder that is never made holds none
            # of the customer's. Claude Code's own shell snapshot still sources ~/.zshrc or ~/.bashrc
            if sys.platform != "win32":
                env["ZDOTDIR"] = str(Path(tmp) / "no-startup-files")
            else:  # Windows' names for it: never harmonify's own temp folder (cli._temp_folder)
                env |= {"TEMP": tmp, "TMP": tmp}
        # Claude Code ends a Bash command after 2 minutes by default. One harmonify-build call may wait its whole 9
        # minutes for a build, a cold `hmfy build` takes minutes and `hmfy install` waits up to 25 for the
        # relay; the agent rarely names a timeout
        timeout = "600000" if kind == "build-fix" else "1800000"
        env |= {"BASH_DEFAULT_TIMEOUT_MS": timeout, "BASH_MAX_TIMEOUT_MS": timeout}
        ps = _powershell()  # Claude Code's PowerShell tool in harmonify's box, the list pass's too
        if m is not None and (kind != "inventory" or ps) and not OWN_SANDBOX:  # harmonify's box, from this environment
            if ps:
                from harmonify.system.box import claude_windows

                env |= claude_windows.ENV  # failing closed
            env |= box_env(m, kind, env, self.checking)
            if sys.platform == "win32" and env.get("HTTPS_PROXY"):  # the hook is on this computer: never via a proxy
                env["NO_PROXY"] = ",".join(x for x in (env.get("NO_PROXY"), "127.0.0.1", "localhost") if x)
        return env

    def env(self, m: Migration | None, kind: Kind = "migrate") -> dict[str, str]:
        return self._base_env(m, kind) | self.login_env(m)

    def command(self, m: Migration, model: str, effort: str, kind: Kind = "migrate", note: str = "",
                unit: str = "", prompt: str = "") -> list[str]:
        program = str(self.program() or "claude")
        folder, home = m.data / "claude", self.home()
        if kind == "build-fix":
            from harmonify.migration import build_fix

            allow, deny = build_fix_rules(projects_folder(m.build_copy, home), m.build_copy, build_fix.hidden(m), home)
        else:
            allow, deny = session_rules(projects_folder(m.work, home), home)
            deny += self.extra_deny
        # the agent's tool's values (the relay's token): outside the agent's folder already, denied all the same
        deny.append(f"Read({rule_glob(system_env.agent_file(m.data, kind).parent)}/**)")
        for gitdir in (m.history, m.data / "git-build"):  # the project's Git history and a build's .git: the
            deny.append(f"Read({rule_glob(gitdir)}/**)")  # builds' alone
        sandbox = own_sandbox(m, kind, home)
        if kind == "build-fix":
            argv = build_fix_command(program, model, effort, round_settings(folder, "build-fix-settings.json", allow,
                                                                            deny, m.build_copy, sandbox))
        else:
            argv = session_command(program, model, effort,
                                   round_settings(folder, "settings.json", allow, deny, m.work, sandbox),
                                   backend.prompt(note, prompt))
        # the customer chose to keep their own skills on: their skills folder as a plugin, and the flag that
        # switches skills off goes (settings.json keeps Claude Code's bundled skills off)
        if self.own_skills() and (plugin := own_skills_plugin()) is not None:
            return [argv[0], "--plugin-dir", str(plugin), *(a for a in argv[1:] if a != "--disable-slash-commands")]
        return argv

    def takes_messages(self, m: Migration) -> bool:
        return True

    def talk(self, argv: list[str]) -> tuple[list[str], Talk]:
        """The same command with its prompt as the first message on its input, which stays open: the AI gets what
        is written there at its next step, and Claude Code prints it back as it does (2.1.346). For a round nobody
        talks to, the AI service gets the same requests as from the prompt as an argument."""
        at = argv.index("-p")
        return [*argv[:at + 1], *argv[at + 2:], "--input-format", "stream-json", "--replay-user-messages"], \
            ClaudeTalk(argv[at + 1])

    def inventory_command(self, m: Migration, model: str, effort: str, prompt: str, goal: str = "INVENTORY-GOAL.md",
                          answers: str = "answer.json", unit: str = "") -> list[str]:
        """The list pass: Read, Glob and Grep only, in m.inventory and work/source/ (the copy without
        the withheld files), never harmonify-data/'s other folders, and Write and Edit only for ./{answers} (its rows,
        inventory_answer); on Linux and macOS any command in Claude Code's sandbox, writing m.inventory and temp as
        Codex's pass, on Windows with a process container any PowerShell command in harmonify's box, the
        same (claude_windows), on a Windows without one none; no web, MCP server, sub-agent or skill. Only Read rules
        allow reading: they cover Glob and Grep too, while a bare Glob or Grep allow would match every path. `goal`
        only names the pass's goal file (the prompt reads it); `answers` is a file name or glob in m.inventory. First,
        the route check prepare_round started (Windows)."""
        self.route_checked()
        allow, deny = rule_flags(projects_folder(m.inventory, self.home()), build_fix=True, home=self.home())
        allow += [f"Read({rule_path(m.work / 'source')}/**)", f"Write(./{answers})", f"Edit(./{answers})"]
        # the withheld places and harmonify's own folders (box.HARMONIFYS), as its commands' sandbox
        deny += [f"Read({rule_glob(m.data / name)}/**)" for name in ("original", "build-copy", "records", "android-build",
                                                                     *box.HARMONIFYS)]
        (allow if OWN_SANDBOX else deny).append("Bash")  # Windows: PowerShell's, in harmonify's box (claude_windows)
        # beside the rounds', never in m.inventory, which the pass's commands may write
        settings = round_settings(m.data / "claude", "inventory-settings.json", allow, deny, m.inventory,
                                  own_sandbox(m, "inventory", self.home(), self.checking))
        return build_fix_command(str(self.program() or "claude"), model, effort, settings, prompt)

    def own_skills_words(self) -> str:
        return t("ai.own_skills.claude", folder=own_home() / "skills")

    _box_failed = ""  # Claude Code's own words when its sandbox couldn't start in this session (SANDBOX_FAILED)

    def saved(self, line: bytes) -> bool:
        # a piece of a block (most of a partial stream's lines): its start and end say all the screen needs. Quotes
        # inside a JSON string are escaped, so these only match the line's own keys
        return not (b'"stream_event"' in line and b'"content_block_delta"' in line)

    def events(self, line: str) -> list[Event]:
        found = parse(line)
        for e in found if OWN_SANDBOX and not self._box_failed else ():
            if isinstance(e, (ToolResult, Ended, Stderr)) and SANDBOX_FAILED.search(e.text):
                self._box_failed = " ".join(e.text.split())[:300]
        return found

    def session_started(self, m: Migration, stream: Path) -> None:
        self._box_failed = ""
        super().session_started(m, stream)

    def round_refusal(self) -> str:
        """Claude Code's sandbox couldn't start: it refuses every command and the session would go on."""
        return t("ai.claude_sandbox_failed", said=self._box_failed) if self._box_failed else ""

    def round_failure(self) -> str:
        return self.round_refusal()  # it ended first: refused to start (failIfUnavailable)

    def api_url(self, login: str) -> str:
        return "https://api.anthropic.com"  # both logins: ANTHROPIC_BASE_URL is never passed

    def login_command(self, device: bool = False) -> list[str]:
        return [str(self.program() or "claude"), "auth", "login"]

    def update_command(self) -> str:
        return "claude update"

    def managed(self) -> list[str]:
        """The company-managed settings sources on this computer, by existence only: never read."""
        if sys.platform == "win32":
            found = [str(p) for name in MANAGED if (p := managed_dir() / name).exists()]
            import winreg

            for root, where in ((winreg.HKEY_LOCAL_MACHINE, "HKLM"), (winreg.HKEY_CURRENT_USER, "HKCU")):
                try:
                    with winreg.OpenKey(root, r"SOFTWARE\Policies\ClaudeCode") as k:
                        winreg.QueryValueEx(k, "Settings")
                    found.append(rf"{where}\SOFTWARE\Policies\ClaudeCode")
                except OSError:
                    pass
            return found
        found = [str(p) for name in MANAGED if os.path.lexists(p := managed_dir() / name)]
        if sys.platform == "darwin":  # an MDM profile's managed preferences (Jamf, Kandji), the user's and the Mac's
            import getpass

            found += [str(p) for p in (MAC_MANAGED / getpass.getuser() / f"{MAC_DOMAIN}.plist",
                                       MAC_MANAGED / f"{MAC_DOMAIN}.plist") if os.path.lexists(p)]
        return found

    def after_round(self, m: Migration, started: Started | None, stream: Path, kind: Kind = "migrate",
                    code: int | str | None = None) -> None:
        """The session's counts read to its transcript's end (Backend.end_counting; `code`: the exit they keep), then
        the transcript moved beside `stream` and the rest Claude Code kept under ~/.claude for the session deleted.
        `started`: the raw first start event; else the saved stream's (masked: a masked work path deletes nothing).
        `kind`: whose box ends (Windows)."""
        if sys.platform == "win32":  # the round's box for its commands (box_env); an inventory pass's beside it stays
            from harmonify.system.box import windows

            windows.end_services(kind)
        self.end_counting(code)
        if started is None:
            try:
                lines = stream.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                lines = []
            started = next((e for line in lines for e in parse(line) if isinstance(e, Started)), Started(""))
        cleanup(m, started.session_id, started.cwd, stream, self.home())

    def fix(self, text: str) -> str:
        return errors.fix(text)

    def installer(self) -> list[str]:
        if sys.platform == "win32":
            return [host.powershell(), "-NoProfile", "-Command", "irm https://claude.ai/install.ps1 | iex"]
        return ["bash", "-c", "curl -fsSL https://claude.ai/install.sh | bash"]

    def models(self) -> tuple[list[Model], str]:
        """Claude Code's own list, from its reply to `initialize`, which sends no prompt; else the last one kept."""
        if self.program() is not None and (listed := self._parse_models(self._initialize())):
            self._keep_models(listed)
            return self._offered(listed), ""
        return self._kept_models()

    def model_note(self, name: str) -> str:
        return "config.model_note.fable" if name.startswith(("fable", "claude-fable-")) else ""

    def _initialize(self) -> str:
        """What Claude Code answers to the SDK's `initialize` request, "" when it can't. It holds the account's email:
        never logged. With the inventory's settings: this starts a session, which runs plugins' hooks otherwise."""
        argv = [str(self.program()), "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--setting-sources", "", "--settings", str(HERE / "inventory-settings.json"), "--strict-mcp-config",
                "--no-session-persistence"]
        asked = {"type": "control_request", "request_id": "models", "request": {"subtype": "initialize"}}
        try:
            return subprocess.run(argv, env=self.env(None), input=json.dumps(asked) + "\n",
                                  cwd=config.private_dir(config.config_dir() / "claude-check", own=True),
                                  capture_output=True, encoding="utf-8", errors="replace", timeout=TIMEOUT).stdout
        except (config.ConfigError, OSError, subprocess.TimeoutExpired):
            return ""

    def _parse_models(self, text: str) -> list[Model]:
        """The current models of an `initialize` reply ({"models": [{value, resolvedModel, supportedEffortLevels}]}), each
        by its exact version; the saved alias too, so it stays picked. Left out: the account's default, older versions
        ("overflow") and the [1m] forms (the plain names already run with the 1M window)."""
        found: dict[str, Model] = {}
        saved = config.get("claude_model")[0]
        for line in text.splitlines():
            reply = _json_or_none(line)
            for key in ("response", "response", "models"):
                reply = reply.get(key) if isinstance(reply, dict) else None
            for e in reply if isinstance(reply, list) else []:
                if not isinstance(e, dict) or e.get("overflow") is True:
                    continue
                exact, value = str(e.get("resolvedModel") or "").partition("[")[0], e.get("value")
                for name in (exact, value if value == saved else None):
                    if model := self._listed_model(name, e.get("supportedEffortLevels") or self.efforts):
                        found.setdefault(model.name, model)
        return list(found.values())
