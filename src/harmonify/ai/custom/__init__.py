"""Your own AI service: any address that speaks OpenAI's Responses format (Codex drives it) or Anthropic's (Claude
Code drives it), with the customer's own key and model. Here: the two AI tools pointed at it, and the test before it is
saved. What the customer entered is `service`'s, what the service says about its model `model`'s. The key goes to that
service alone, from the AI tool's own process or harmonify's own small requests; each tool runs on a folder of
harmonify's own, so the customer's ChatGPT or Claude sign-in never goes to this service."""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from harmonify import config
from harmonify.ai import claude_code, codex
from harmonify.ai.backend import (
    CUSTOM_KEY_VAR, AccountError, Ended, Event, Kind, Login, Model, Started, ToolResult, ToolUse, record, run_of,
)
from harmonify.ai.custom.model import (
    CLAUDE_EFFORTS, CLAUDE_LEAST, CLAUDE_SPARE, COMPACT_AT, COMPACT_LEAST, Levels, below, effort_words, levels, limits,
    patient, probe, reported,
)
from harmonify.ai.custom.service import (
    FORMATS, Service, check_url, current, forget_key, kept_elsewhere, key_of, of_run, pin, save, saved, saved_effort,
    stored_key, trying,
)
from harmonify.messages import t
from harmonify.migration import log

if TYPE_CHECKING:
    from harmonify.migration.layout import Migration

__all__ = [  # what the rest of harmonify uses of the service and its model
    "CLAUDE_EFFORTS", "FORMATS", "CustomClaude", "CustomCodex", "Levels", "Service", "Tried", "backend", "check_url",
    "current", "effort_words", "forget_key", "key_of", "levels", "of_run", "pin", "probe", "reported", "save", "saved",
    "saved_effort", "stored_key", "trying",
]

LOG = log.logger("codex")
# the shared messages whose wording for a custom service has a name of its own (the others: `<key>.custom`)
WORDINGS = {"ai.logged_out": "ai.custom.unset", "ai.logged_out.fix": "ai.custom.unset.fix",
            "ai.key_danger.ask": "ai.custom.danger.ask", "ai.key_danger.warn": "ai.custom.danger.warn",
            "ai.key_danger.done.yes": "ai.custom.danger.done.yes", "ai.key_fix.own": "ai.key_fix.custom",
            "ack.short.key": "ack.short.custom"}
PROVIDER = "harmonify-custom"  # Codex's id for the service (its `model_provider`)
NO_KEY = "no-key"  # Claude Code starts no session without a sign-in: a service without a key gets this placeholder
CHECK = Path(__file__).with_name("check.png")  # the test picture: these digits and nothing else
DIGITS = "4815"
PROMPT = ("Open the picture check.png in this folder with your tool for viewing a file or an image, then reply with "
          "only the digits written in it.")
TIMEOUT = 180  # the whole test session
# a service's words for a request longer than it takes, and Codex's own: for the refusals it knows, and for HTTP 413
TOO_LONG = re.compile(r"context[ _](?:length|window|size|limit)|(?:prompt|input)(?: is)? too long|prompt exceeds max"
                      r"|maximum (?:allowed )?(?:prompt|input|model) length|max_model_len|(?:input|prompt) token count"
                      r"|range of input length|model token limit|reduce the length of the|unexpected status 413", re.I)
# Codex's own words for a service's HTTP answer (never the service's): what each means for a customer's own key
STATUS = ((re.compile(r"unexpected status 40[13]\b"), "logged-out"), (re.compile(r"unexpected status 404\b"), "model-unavailable"),
          (re.compile(r"unexpected status 402\b"), "credit"),
          (re.compile(r"exceeded retry limit, last status: 429\b"), "usage-limit"))
# in Claude Code's environment: no effort level sent. Without it Claude Code sends high when none was chosen; it
# overrides --effort, so only then (measured with 2.1.354)
NO_EFFORT = {"CLAUDE_CODE_EFFORT_LEVEL": "auto"}


@dataclass(frozen=True)
class Tried:
    """A test's outcome: `why` "" when a run can start; `images` False when the answer lacked the picture's digits
    (read wrong, or never seen: harmonify can't tell which); `rejected` when the service refused the effort level."""
    why: str = ""
    images: bool = True
    rejected: bool = False


class _Account:
    """What a custom service's backend is, whichever tool drives it."""
    name = "custom"
    login_text = "harmonify config ai"
    settings = ("url", "format", "model", "effort", "key")
    priced = False  # the tool's estimate is at its maker's prices
    effort_optional = True
    service: Service
    tool: str

    @property
    def reported(self) -> str:
        return self.service.reported

    def for_run(self, run: dict[str, object]) -> CustomCodex | CustomClaude:
        return backend(run)

    def for_migration(self, m: Migration) -> CustomCodex | CustomClaude:
        return backend(run_of(record(m)))

    def pin(self) -> None:
        pin(self.service)

    def recorded(self) -> dict[str, object]:
        return {"custom": self.service.record()}

    def run_settings(self) -> dict[str, object]:
        return {"model": self.service.model, "effort": saved_effort()} | self.recorded()

    def replacement(self, model: str) -> dict[str, object]:
        """The same service with its model's name put right, never another address or format than it started with; its
        effort level is the one tested with that model."""
        now = saved()
        if (now.url, now.format) != (self.service.url, self.service.format) or now.model in ("", model):
            return {}
        return {"model": now.model, "custom": now.record(), "effort": saved_effort()}

    def wording(self, key: str) -> str:
        return WORDINGS.get(key) or super().wording(key)  # type: ignore[misc]

    def run_words(self, run: dict[str, object], login: str) -> str:
        return t("status.ai.custom", ai=t("config.value.custom"), how=self.how_words(login),
                 effort=effort_words(str(run.get("effort") or ""), self.reported))

    def billed_as(self, login: Login) -> str:
        return f"{self.name}:{login.how}:{self.provider}:{self.service.model}"

    def cautions(self) -> list[str]:
        return [t("ai.custom.danger.untested"), *([] if self.service.images else [t("ai.custom.danger.images")])]

    def about(self, version: str, login: Login) -> list[tuple[Literal["ok", "warn"], str]]:
        """What it is, its key by presence, and what wasn't tested."""
        s = self.service
        return [("ok", t("ai.ok.custom", tool=self.tool, version=version, how=self.how_words(login.how))),
                ("ok", t("ai.custom.key.saved" if s.key else "ai.custom.key.none", host=s.host)),
                ("warn", t("ai.custom.untested" if s.images else "ai.custom.no_images", model=s.model))]

    def set_up(self) -> bool:
        return self.service.ready

    def ask_setup(self) -> bool | None:
        from harmonify.cli import custom_flow

        return custom_flow.run()

    @property
    def provider(self) -> str:
        return self.service.host or t("config.value.custom")

    @property
    def shown(self) -> str:
        return self.service.model or self.provider

    @property
    def consent_id(self) -> str:
        return f"custom:{self.service.host}"

    def own_skills(self) -> bool:  # the tool's folder is harmonify's own: it holds none of the customer's
        return False

    def key_chosen(self) -> bool:
        return True

    def login(self) -> Login:
        """Ready when a tested service is saved; its key's presence by the settings alone, never a read of the
        password store. A key kept for another host refuses, saying which."""
        s = self.service
        if not s.ready:
            return Login(False)
        if kept_elsewhere(s):
            raise config.ConfigError.keyed("ai.custom.other_host", host=s.host)
        return Login(True, "api_key", source="custom")

    def live(self, fresh: bool = False) -> Login:
        return super().live(fresh=True)  # type: ignore[misc]  # from the settings alone: never another service's

    def how_words(self, kind: str, source: str = "", plan: str = "") -> str:
        return t("ai.how.custom", model=self.service.model or "?", host=self.service.host or "?")

    def models(self) -> tuple[list[Model], str]:
        return [], ""

    def api_url(self, login: str) -> str:
        return self.service.url

    def newer_effort(self, effort: str) -> str | None:
        return None  # the service's levels aren't the tool's: a higher one is the customer's choice

    def _refuses(self, effort: str) -> bool:
        """Whether the service refuses `effort` itself: a tiny request at it is refused, one without a level answered.
        Never read from the error's words, which each service and tool writes its own way."""
        key = key_of(self.service)
        return (patient(self.service, key, effort)[0] in (400, 422)
                and patient(self.service, key, "")[0] == 200)

    def try_out(self, effort: str = "") -> Tried:
        """One small session of the real tool against the service at `effort` ("": none sent), with no project data
        (ConfigError: the tool or its sandbox refused before anything was sent)."""
        from harmonify import masking

        events, viewed, said = self._test(effort)  # type: ignore[attr-defined]
        said = masking.active().text(" ".join(said.split()))
        account = next((e.kind for e in events if isinstance(e, AccountError)), "")
        end = next((e for e in reversed(events) if isinstance(e, Ended)), None)
        host, model = self.service.host, self.service.model
        if effort and (end is None or not end.ok) and self._refuses(effort):
            return Tried(t("ai.custom.test.effort", host=host, model=model, effort=effort, said=said[:300]),
                         rejected=True)
        said = said[:300]
        if account in ("logged-out", "key-refused"):
            return Tried(t("ai.custom.test.key", host=host))
        if account == "model-unavailable":
            return Tried(t("ai.custom.test.model", host=host, model=model))
        if end is None or not end.ok:
            return Tried(t("ai.custom.test.no_images" if viewed else "ai.custom.test.failed", host=host, model=model,
                           said=said or "?"))
        if not viewed:  # an answer without the tool call, whatever it says
            return Tried(t("ai.custom.test.no_tools", model=model))
        return Tried(images=DIGITS in re.sub(r"\D", "", end.text))


def _folder() -> Path:
    """The test's own folder, emptied, with the picture in it."""
    from harmonify.system import files

    folder = config.private_dir(config.config_dir() / "custom-check", own=True, refuse_link=True)
    for name in [p.name for p in folder.iterdir()]:
        files.remove_tree(folder, name)
    shutil.copyfile(CHECK, folder / "check.png")
    return folder


def _session(argv: list[str], env: dict[str, str], cwd: Path) -> tuple[str, str]:
    try:
        r = subprocess.run(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                           errors="replace", timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return "", t("ai.custom.test.timeout", seconds=TIMEOUT)
    except OSError as e:
        return "", type(e).__name__
    return r.stdout, r.stderr


class CustomCodex(_Account, codex.Codex):
    model_provider = PROVIDER
    web_search = "disabled"  # OpenAI's own server-side tool: another service may refuse a request that names it

    def __init__(self, service: Service) -> None:
        super().__init__()
        self.service = service

    def home(self) -> Path:
        return config.config_dir() / "custom-codex"

    def tool_env(self, codex_home: Path | None = None) -> dict[str, str]:
        # made here, before Codex starts: Codex refuses a CODEX_HOME that isn't there
        return super().tool_env(codex_home or config.private_dir(self.home(), own=True, refuse_link=True))

    def login_env(self, m: Migration | None) -> dict[str, str]:
        return {CUSTOM_KEY_VAR: key} if (key := key_of(self.service)) else {}

    def session_folder(self) -> Path | None:
        return None  # its own Codex folder is harmonify's already

    def session_home(self) -> Path | None:
        return self.home()  # harmonify's own already, the service's key in the session's environment

    def account_args(self, listed: dict[str, tuple[str, bool]]) -> list[str]:
        """The service as Codex's own provider settings: its key by the name of a variable only Codex's own process
        holds (never in the commands' table), and no OpenAI sign-in."""
        table: dict[str, object] = {"name": "Your own AI service", "base_url": self.service.url, "wire_api": "responses",
                                    "requires_openai_auth": False, "supports_websockets": False}
        if self.service.key:
            table["env_key"] = CUSTOM_KEY_VAR
        return codex._c("model_provider", PROVIDER) + codex._c(f"model_providers.{PROVIDER}", table)

    def build(self, m: Migration | None, kind: Kind = "migrate") -> codex.Limits:
        lim = super().build(m, kind)
        lim.exec_args += codex._c("model_auto_compact_token_limit", self.compact_at(m))
        return lim

    def compact_at(self, m: Migration | None) -> int:
        """Where the next session of `m` compacts (Codex takes the smaller of this and 90% of the model's window): as
        its limits say, and below the largest request the service took in a session it then refused as too long, in
        this migration and with this model."""
        from harmonify.migration import records

        if m is None:
            return COMPACT_AT
        took = [r["took"] for r in records.read(m)
                if r.get("type") == "too-long" and r.get("model") == self.service.model and type(r.get("took")) is int]
        return min([limits(self.service).compact_at(), *(below(t) for t in took if t >= COMPACT_LEAST)])

    def after_round(self, m: Migration, started: Started | None, stream: Path, kind: Kind = "migrate",
                    code: int | str | None = None) -> None:
        """Every kind of session ends here: one the service refused as too long is recorded for `compact_at`. No
        number comes from the refusal: each service words it its own way, and Codex replaces some with its own."""
        from harmonify.migration import endings, records

        watch = self.watch
        super().after_round(m, started, stream, kind, code)
        end = endings.ended(stream, self)
        if watch is None or end is None or end.ok or not TOO_LONG.search(end.text):
            return
        records.append(m, "too-long", stream=stream.name, model=self.service.model,
                       took=watch.counter.parser.largest)
        LOG.warning(f"{stream.name}: the AI service refused a request as too long, after one of "
                    f"{watch.counter.parser.largest:,} tokens; the next session compacts at {self.compact_at(m):,}")

    def effort_args(self, effort: str) -> list[str]:
        return super().effort_args(effort) if effort else []  # none chosen: the service's own default

    def events(self, line: str) -> list[Event]:
        out = super().events(line)
        if any(isinstance(e, AccountError) for e in out):
            return out
        for i, e in enumerate(out):
            if isinstance(e, Ended) and not e.ok and (kind := next((k for p, k in STATUS if p.search(e.text)), "")):
                return [*out[:i], AccountError(kind, e.text), *out[i:]]  # type: ignore[arg-type]
        return out

    def _test(self, effort: str) -> tuple[list[Event], bool, str]:
        """A read-only session in harmonify's own check folder, in the sandbox a feature-list pass runs in, with no
        command tool: the model can only view the picture."""
        folder = codex.check_dir()
        shutil.copyfile(CHECK, folder / "check.png")
        self.prepare_round(None, "inventory")  # type: ignore[arg-type]
        lim, head = self._exec(None, self.service.model, effort, "inventory")  # type: ignore[arg-type]
        listed = codex.features_list(self.program(), self.tool_env(codex.empty_home()))  # type: ignore[arg-type]
        off = [a for n in ("shell_tool", "unified_exec") if n in listed and n not in lim.off for a in ("--disable", n)]
        argv = [*head, *off, *codex._c("web_search", "disabled"), *codex._c(f"mcp_servers.{codex.MCP}.enabled", False),
                *codex._c("developer_instructions", "harmonify checks this AI service. Do only what the prompt asks."),
                *(codex._c("cli_auth_credentials_store", lim.store) if lim.store else []), PROMPT]
        try:
            out, err = _session(argv, self.env(None, "inventory"), folder)
            events = [e for line in out.splitlines() for e in self.events(line)]
            thread = next((e.session_id for e in events if isinstance(e, Started)), "")
            log = self.log_file(thread) if thread else None
            # the model's own call of the image tool on the test's picture, as Codex logged it
            viewed = log is not None and any(
                '"view_image"' in line and "check.png" in line and "function_call" in line
                for line in log.read_text(encoding="utf-8", errors="replace").splitlines())
            if log is not None:
                log.unlink()
        finally:
            (folder / "check.png").unlink(missing_ok=True)
            codex._clear_logged(codex._state_dir(None, "inventory"))
        return events, viewed, next((e.text for e in reversed(events) if isinstance(e, Ended) and not e.ok), err)


class CustomClaude(_Account, claude_code.ClaudeCode):
    def __init__(self, service: Service) -> None:
        self.service = service

    extra_deny = ("WebSearch",)  # Anthropic's own server-side tool: another service doesn't run it

    def home(self) -> Path:
        return config.config_dir() / "custom-claude"

    def home_env(self) -> dict[str, str]:
        return {"CLAUDE_CONFIG_DIR": str(config.private_dir(self.home(), own=True, refuse_link=True))}

    def login_env(self, m: Migration | None) -> dict[str, str]:
        """The service for Claude Code's own process: its address, its key as the bearer token (the round's sandbox
        unsets it for every command), every model slot the one model, and nothing sent to Anthropic."""
        model = self.service.model
        return {"ANTHROPIC_BASE_URL": self.service.url, "ANTHROPIC_AUTH_TOKEN": key_of(self.service) or NO_KEY,
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "ANTHROPIC_SMALL_FAST_MODEL": model,
                "CLAUDE_CODE_SUBAGENT_MODEL": model,
                **{f"ANTHROPIC_DEFAULT_{tier}_MODEL": model for tier in ("HAIKU", "SONNET", "OPUS")}}

    def env(self, m: Migration | None, kind: Kind = "migrate") -> dict[str, str]:
        """In a migration also the model's size, which Claude Code can't know (it takes 1,000,000 tokens for a model
        it doesn't know), and the window it compacts in, the only one it follows for a Claude model."""
        out = super().env(m, kind)
        if m is None:
            return out
        size = limits(self.service).size
        if size < CLAUDE_LEAST:
            return out | {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(COMPACT_AT)}
        size -= CLAUDE_SPARE
        return out | {"CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(size),
                      "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(min(COMPACT_AT, size))}

    def effort_env(self, effort: str) -> dict[str, str]:
        return {} if effort else NO_EFFORT  # none chosen: the service's own default

    def command(self, m: Migration, model: str, effort: str, kind: Kind = "migrate", note: str = "",
                unit: str = "", prompt: str = "") -> list[str]:
        return _no_effort(super().command(m, model, effort, kind, note, unit, prompt), effort)

    def inventory_command(self, m: Migration, model: str, effort: str, prompt: str, goal: str = "INVENTORY-GOAL.md",
                          answers: str = "answer.json", unit: str = "") -> list[str]:
        return _no_effort(super().inventory_command(m, model, effort, prompt, goal, answers, unit), effort)

    def _test(self, effort: str) -> tuple[list[Event], bool, str]:
        """A session whose only tool is Read, allowed in the test's own folder alone: no command can run."""
        import json

        folder = _folder()
        settings = folder / "settings.json"
        settings.write_text(json.dumps({"permissions": {"allow": [f"Read({claude_code.rule_path(folder)}/**)"],
                                                        "deny": []}}), encoding="utf-8")
        argv = [str(self.program() or "claude"), "-p", PROMPT, "--model", self.service.model, "--output-format",
                "stream-json", "--verbose", "--disable-slash-commands", "--setting-sources", "", "--settings",
                str(settings), "--strict-mcp-config", "--permission-mode", "dontAsk", "--tools", "Read",
                *(["--effort", effort] if effort else [])]
        # one retry: Claude Code 2.1.319 retried a refused key (401) past the test's whole time, so a wrong key
        # read as "no answer"; capped, it ends at once with the service's refusal
        out, err = _session(argv, self.env(None) | {"CLAUDE_CODE_MAX_RETRIES": "1"} | self.effort_env(effort), folder)
        events = [e for line in out.splitlines() for e in self.events(line)]
        for e in events:  # what Claude Code kept for the session in harmonify's own folder for it
            if isinstance(e, Started) and claude_code.UUID.fullmatch(e.session_id):
                claude_code.forget(e.session_id, claude_code._folders(e.session_id, self.home()), self.home())
        # the model's own Read of the test's picture, answered with the picture (never a refused or failed read)
        reads = {e.id for e in events if isinstance(e, ToolUse) and e.name == "Read"
                 and any(p.endswith("check.png") for p in e.paths)}
        viewed = any(isinstance(e, ToolResult) and e.id in reads and not e.error for e in events)
        return events, viewed, next((e.text for e in reversed(events) if isinstance(e, Ended) and not e.ok), err)


def _no_effort(argv: list[str], effort: str) -> list[str]:
    """Without `--effort <word>` when no level was chosen for the service (`NO_EFFORT` then keeps Claude Code from
    sending its own)."""
    if effort:
        return argv
    i = argv.index("--effort")
    return argv[:i] + argv[i + 2:]


def backend(run: dict[str, object] | None = None) -> CustomCodex | CustomClaude:
    """The backend of the custom service: a migration's own (`run`, its record's) or the one in the settings."""
    service = of_run(run) if run is not None else current()
    return CustomClaude(service) if service.format == "anthropic" else CustomCodex(service)  # none chosen: not ready
