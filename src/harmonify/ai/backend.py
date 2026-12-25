"""The AI tool behind a migration, as the loop, the screen and doctor need it: one small `Backend` per tool, each
beside its own native files under ai/, and the neutral events every reader of a round's stream (the log, "Now", the
round's ending) reads instead of the tool's own lines."""

from __future__ import annotations

import functools
import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from harmonify.system import files

if TYPE_CHECKING:
    from harmonify.ai import session_log
    from harmonify.ai.custom import Service
    from harmonify.system import box
    from harmonify.migration.layout import Migration

NAMES = ("gpt", "claude", "custom")  # custom: the customer's own AI service (harmonify.ai.custom)
TOOLS = ("gpt", "claude")  # one per AI tool (driver), by the AI that signs in to it itself
PROTECTION_ERRORS = frozenset({"ai.codex_sandbox_failed", "ai.codex_needs_unsandboxed", "ai.codex_unrecognized",
                              "ai.codex_config_unreadable", "ai.codex_managed_unreadable", "box.stopped_copy",
                              "box.stopped"})
# the login kinds harmonify works out live at every start: the tool's own subscription, an API key saved in the
# tool, an API key from harmonify's environment, a subscription token from it
LOGINS = ("subscription", "api_key", "api_key_env", "token_env")
KEY_KINDS = frozenset({"api_key", "api_key_env"})  # billed per use: the danger question, the billing line
# every login variable: present ones are masked and only the chosen kind's is passed; never read for its value
# otherwise. OPENAI_API_KEY is never passed (exec ignores it)
LOGIN_VARS = {"CODEX_API_KEY": "OpenAI", "OPENAI_API_KEY": "OpenAI", "ANTHROPIC_API_KEY": "Anthropic",
              "CLAUDE_CODE_OAUTH_TOKEN": "Anthropic"}
# model, effort; custom: the customer's own model, and no effort level sent unless one was chosen (custom_effort)
DEFAULTS = {"claude": ("claude-opus-5-5", "medium"), "gpt": ("gpt-6.1-sol", "medium"), "custom": ("", "")}
# the custom service's key, in the AI tool's own process alone: never in a command's environment
CUSTOM_KEY_VAR = "HARMONIFY_CUSTOM_AI_KEY"
# a session's kind: the agent's round, the build-fix agent's, or a read-only pass of the independent feature
# list beside round 1 (no agent tool: system_env.TOOLS has no entry for it, and nothing looks one up for it)
Kind = Literal["migrate", "build-fix", "inventory"]
# the prompt every round starts with, whatever the tool: GOAL.md is the core
PROMPT = (
    "Read GOAL.md, then JOURNAL.md if it exists, and continue the work toward the goal. "
    "Keep working until every row of the feature list is closed; don't stop to hand over. Keep ./migrated "
    "building, the feature list current (hmfy verdict) and JOURNAL.md current (your notes and what to do next) "
    "as you go."
)


def prompt(note: str = "", own: str = "") -> str:
    """PROMPT (or `own`: an interactive step's, harmonify.migration.interactive), then `note` when harmonify has
    something the round must do first (what the last round left on a phone)."""
    return f"{own or PROMPT} {note}" if note else own or PROMPT

# the build-fix agent's prompt: BUILD-GOAL.md is its core
BUILD_PROMPT = (
    "Read BUILD-GOAL.md, then BUILD-JOURNAL.md if it exists, and continue making the debug build succeed. "
    "Before you stop, keep BUILD-JOURNAL.md current."
)
# the independent feature list's two passes: INVENTORY-GOAL.md is their core
INVENTORY_PROMPTS = {
    "maker": 'Read INVENTORY-GOAL.md and do its part "Make the list". Write the main features and the rows to '
             'answer.json.',
    "missing": 'Read INVENTORY-GOAL.md and MAKER-ROWS.json and do its part "Find what the list misses". Write your '
               'answer to answer.json.',
}
INSPECT_PROMPT = ("Read INSPECT-GOAL.md and INSPECT-ROWS.json and do what the goal says: write each batch's answers "
                  "to answer-<batch>.json as soon as that batch is done.")
TRANSLATE_PROMPT = ("Read TRANSLATE-GOAL.md and TRANSLATE-TEXTS.json and do what the goal says: write one "
                    "answer-<batch>.json per batch.")
RESORT_PROMPT = "Read RESORT-GOAL.md and RESORT-ROWS.json and do what the goal says: write answer.json."
ANSWER_MAX = 4 * 1024 * 1024  # a list pass's answer file, read at most this much


@dataclass(frozen=True)
class Login:
    """A live login: `ok` with its kind (one of LOGINS), else signed out. "Can't check" and the refusals raise their
    keyed ConfigError instead."""
    ok: bool
    how: str = ""
    plan: str = ""  # Claude's subscriptionType; Codex ""
    org: str = ""
    source: str = ""  # a key kind's: "env", "saved" or "managed" (ai.key_source.*)
    name: str = ""  # the environment variable an environment kind passes
    both: bool = False  # a subscription and an environment key both there: the `<ai>_login` setting chose


@dataclass(frozen=True)
class Tokens:
    input: int = 0
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0

    def __str__(self) -> str:
        return (f"tokens in {self.input:,}, cache write {self.cache_write:,}, cache read {self.cache_read:,}, "
                f"out {self.output:,}")


@dataclass(frozen=True)
class Started:
    session_id: str
    cwd: str = ""  # the session's folder as the tool names it (the raw line's: the saved copy is masked)
    detail: str = ""  # the tool's own words about itself, for the log only


@dataclass(frozen=True)
class ToolUse:
    id: str
    name: str  # the tool's own name (Bash, Edit, WebSearch, mcp__hulistmi__search)
    command: str = ""  # a shell tool's command
    paths: tuple[str, ...] = ()  # the paths (or the URL) it names
    query: str = ""


@dataclass(frozen=True)
class ToolResult:
    id: str
    error: bool
    refused: bool  # the tool's own permission check refused it
    text: str
    measured: bool = True  # False: the call returns nothing (Codex's file change), so its text has no size to log


@dataclass(frozen=True)
class RateLimit:
    rejected: bool  # rejected and not carried on by the user's own extra usage
    resets_at: float | None
    kind: str  # the tool's own words for which limit, for the log


@dataclass(frozen=True)
class AccountError:
    kind: Literal["logged-out", "plan-limit", "usage-limit", "key-refused", "credit", "model-unavailable"]
    text: str
    resets_at: float | None = None
    named: bool = True  # False: matched in the tool's error words, not a kind the tool named itself


@dataclass(frozen=True)
class ServiceError:
    """An error the AI service answered that isn't about the account: `busy` (overloaded, down) or another."""
    busy: bool
    text: str


@dataclass(frozen=True)
class Ended:
    ok: bool
    text: str
    turns: int | None
    tokens: Tokens
    cost_usd: float | None


@dataclass(frozen=True)
class Stderr:
    text: str  # a plain line the tool wrote outside its event stream (an unknown flag after an update)


@dataclass(frozen=True)
class Retry:
    text: str  # the AI tool's own notice that it is retrying
    network: bool  # the notice says the connection is the cause
    attempt: int | None = None  # this retry's number and the tool's limit, when the notice says them
    limit: int | None = None
    cause: str = ""  # the error it retries, as the tool says it ("429 Too Many Requests"); "" when it says none
    status: int | None = None  # the HTTP status it retries, when the notice says one


@dataclass(frozen=True)
class Block:
    kind: Literal["thinking", "answer", "compaction"] | None  # what the model streams now; None: that block ended


@dataclass(frozen=True)
class Background:
    count: int  # the commands the AI left running in the background now


Event = (Started | ToolUse | ToolResult | RateLimit | AccountError | ServiceError | Ended | Stderr | Retry | Block
         | Background)


class Talk(ABC):
    """A session that stays open to what the customer says, as its AI tool's own input takes it: what opens
    it, a message while the AI works, and what the tool's lines say back. It only makes and reads lines; whoever
    holds the session's pipe writes them (harmonify.migration.talk)."""

    def __init__(self) -> None:
        self.read: list[str] = []  # the messages the tool said it gave the AI, by id, in order
        self.refused: list[str] = []  # the messages the tool didn't take (the AI's turn ended first): said again
        self.env: dict[str, str] = {}  # what the session's environment needs changed
        self.idle = False  # the AI's turn ended and nothing was said since: the session ends when its input closes
        self.over = False  # the AI's turn failed: the session takes no more, so harmonify judges that round's end

    @abstractmethod
    def start(self) -> bytes:
        """What opens the session: written once, before anything else."""

    @abstractmethod
    def say(self, key: str, text: str) -> bytes | None:
        """Message `key` (a UUID) for the AI, read at its next step; None while the tool can't take one."""

    @abstractmethod
    def hear(self, line: str) -> bytes:
        """A line the tool wrote; returns what it now waits for on its input (b"": nothing)."""

    def shape(self, line: str) -> str:
        """That line as a round with a closed input would have printed it ("": it has none), so the round's stream
        file and every reader of it keep one shape. As it is, unless the tool's open session speaks another."""
        return line


@dataclass(frozen=True)
class Model:
    """One model `harmonify config` offers: the name `<ai>_model` saves and the tool's own --model takes."""
    name: str
    efforts: tuple[str, ...]  # the efforts it takes, of the backend's own, lowest to highest
    default: bool = False  # harmonify's own default (DEFAULTS), never the tool's


class Backend(ABC):
    name: str  # the `ai` setting's value: the account and service a run uses
    driver: str  # the program that runs the sessions, whatever the account: "codex" or "claude"
    tool: str  # "Claude Code"
    provider: str  # "Anthropic"
    oldest: str  # the oldest version harmonify runs; a newer one than any it was tested with is fine
    efforts: tuple[str, ...]  # lowest to highest
    aliases: tuple[str, ...] = ()  # model names that always mean the newest version
    # its commands reach no loopback port, so device commands, `hmfy build` and records go through the mailbox.
    # Routing only, never proof of confinement: box_ready() is that
    sandboxed: bool
    login_text: str  # the tool's own login command, as customers type it
    settings: tuple[str, ...] = ("model", "effort", "login", "own_skills")  # its `<ai>_<name>` settings, as listed
    priced = True  # the tool's own cost estimate is at this service's prices
    effort_optional = False  # a run may ask for no effort level: the service's own default
    reported = ""  # the effort level the service itself named at setup
    service: Service | None = None  # the customer's own AI service it runs on; None: the AI maker's

    def for_run(self, run: dict[str, object]) -> Backend:
        """The backend of a migration whose record holds `run`, whatever the settings say now."""
        return self

    def for_migration(self, m: Migration) -> Backend:
        """`for_run` with the record of `m`, read only by an AI that needs it."""
        return self

    def pin(self) -> None:
        """This backend, a continued migration's own, is its AI's for the rest of the command."""

    def recorded(self) -> dict[str, object]:
        """What a migration's `run` and each run-start keep beside its AI, login, model and effort."""
        return {}

    def run_settings(self) -> dict[str, object]:
        """The model, the effort and what `recorded` adds, for a new migration."""
        from harmonify import config

        return {k: config.get(f"{self.name}_{k}")[0] for k in ("model", "effort")}

    def replacement(self, model: str) -> dict[str, object]:
        """What a migration's `run` takes from today's settings once the service refused its `model`; {}: nothing."""
        from harmonify import config

        new = config.get(f"{self.name}_model")[0]
        return {"model": new} if new != model else {}

    def wording(self, key: str) -> str:
        """The message `key` as this AI words it: `<key>.<ai>` where messages/ has one."""
        from harmonify import messages

        own = f"{key}.{self.name}"
        return own if messages.has(own) else key

    def run_words(self, run: dict[str, object], login: str) -> str:
        """A migration's `run` as status shows it: the AI and how `login` is billed, the model and the effort."""
        from harmonify.messages import t

        name = t(f"config.value.{self.name}") + (", " + self.how_words(login) if login in LOGINS[1:] else "")
        return t("status.ai", ai=name, model=run.get("model", "?"), effort=run.get("effort", "?"))

    def billed_as(self, login: Login) -> str:
        """The danger question's yes for `login`, as recorded: another one is asked again."""
        return f"{self.name}:{login.how}"

    def cautions(self) -> list[str]:
        """What the danger question warns of beside the bill."""
        return []

    def about(self, version: str, login: Login) -> list[tuple[Literal["ok", "warn"], str]]:
        """Doctor's lines for a tool that is ready."""
        from harmonify.messages import t

        return [("ok", t("ai.ok", tool=self.tool, version=version, how=self.how_words(login.how, login.source, login.plan)))]

    def set_up(self) -> bool:
        """Its questions were answered: always, for an AI that is ready once its tool is signed in."""
        return True

    def ask_setup(self) -> bool | None:
        """Asks an AI's own setup questions, install, consent and test included; whether they were answered. None:
        it has none, and setup installs its tool and signs in."""
        return None

    @property
    def consent_id(self) -> str:
        """The key the consent for this account's provider is kept under (consent.json)."""
        return self.provider.lower()

    @property
    def shown(self) -> str:
        """The AI's name as a screen says it ("Claude", "GPT")."""
        from harmonify.messages import t

        return t(f"ai.shown.{self.name}")

    def login_kind(self, m: Migration | None) -> str:
        """The live kind `m`'s start recorded (`run.login`); without a migration, or a record without one, the live
        detection's, run once per command. "" when signed out or it can't be told: never a guess."""
        if m is not None:
            run = record(m).get("run")
            login = run.get("login") if isinstance(run, dict) else None
            if login in LOGINS:
                return str(login)
        return self.live().how

    def live(self, fresh: bool = False) -> Login:
        """The live login, worked out once per command unless `fresh`; a refusal or "can't check" raises its
        keyed ConfigError."""
        if fresh or self.name not in _LIVE:
            _LIVE[self.name] = self.login()
        return _LIVE[self.name]

    def key_chosen(self) -> bool:
        """The `<ai>_login` setting picks the API key for when the tool has both a subscription and a key."""
        from harmonify import config

        return config.get(f"{self.name}_login")[0] == "api_key"

    def own_skills(self) -> bool:
        """The `<ai>_own_skills` setting keeps the customer's own skills on in harmonify's runs (off by
        default: harmonify switches them off for each run). harmonify's own instructions and tools load either way."""
        from harmonify import config

        return config.get(f"{self.name}_own_skills")[0] == "on"

    def own_skills_words(self) -> str:
        """Which skills load with `<ai>_own_skills on`, as this tool really loads them (ai.own_skills.*)."""
        from harmonify.messages import t

        return t(f"ai.own_skills.{self.name}")

    def known_kind(self) -> str:
        """The live kind when this command has already worked it out, else "": never runs the detection. For the
        network code, which the detection itself needs (Codex's environment holds the proxy and the bundle)."""
        found = _LIVE.get(self.name)
        return found.how if found is not None else ""

    @abstractmethod
    def program(self) -> Path | None: ...

    @abstractmethod
    def version(self) -> str | None: ...

    @abstractmethod
    def login(self) -> Login:
        """The live detection: which login a round would use, the key's presence only, never its value."""

    # the "inventory" session about to start is the code check's (inventory._launch): its sandbox hides
    # box.CHECK_HIDDEN too, never a list pass's or the translation's
    checking = False

    @abstractmethod
    def env(self, m: Migration | None, kind: Kind = "migrate") -> dict[str, str]:
        """A session's whole environment: the allowed list plus the tool's own, the one login variable `m`'s kind
        uses, and the session's temp folder from `kind` when there is a migration."""

    def effort_env(self, effort: str) -> dict[str, str]:
        """What a session's environment holds beside its command for `effort`."""
        return {}

    def login_env(self, m: Migration | None) -> dict[str, str]:
        """The one login variable the kind of `m` (the live kind without one) passes, from harmonify's environment."""
        import os

        name = self.login_var(self.login_kind(m))
        return {name: value} if name and (value := os.environ.get(name)) else {}

    def login_var(self, kind: str) -> str:
        """The environment variable an environment kind passes; "" for the others."""
        return ""

    def sign_in_env(self) -> dict[str, str]:
        """What the tool's own login command (setup's AI step) needs beyond harmonify's proxy and NODE_EXTRA_CA_CERTS
        (network.child_env): the tool's own certificate variables, for one that doesn't read Node's."""
        return {}

    @abstractmethod
    def command(self, m: Migration, model: str, effort: str, kind: Kind = "migrate", note: str = "",
                unit: str = "", prompt: str = "") -> list[str]:
        """The session's command line; a migrate round's prompt carries `note` (prompt()), after `prompt` when the
        round is one step of the interactive fix mode. `unit`: the run's unit it starts as (harmonify.system.macrun),
        for a tool whose commands don't inherit its environment."""

    def takes_messages(self, m: Migration) -> bool:
        """A migrate round of `m` can stay open to the customer's messages. False: the round runs with its
        input closed, and a message is given with the next round's start."""
        return False

    def talk(self, argv: list[str]) -> tuple[list[str], Talk]:
        """A migrate round's `command` as one that stays open, and the conversation over its input."""
        raise NotImplementedError

    @abstractmethod
    def inventory_command(self, m: Migration, model: str, effort: str, prompt: str, goal: str = "INVENTORY-GOAL.md",
                          answers: str = "answer.json", unit: str = "") -> list[str]:
        """A read-only pass in `m.inventory`: it follows `goal` and changes no file but `answers`
        there, a file name or a glob (answer-*.json), where it writes its rows."""

    def inventory_answer(self, stream: Path, answer: Path) -> object | None:
        """The JSON the pass wrote to `answer`, read at most ANSWER_MAX; None when missing or bad."""
        data = files.read_beneath(answer.parent, answer.name, ANSWER_MAX)
        try:
            return json.loads(data.decode("utf-8-sig")) if data is not None else None  # PowerShell 5.1 writes a BOM
        except (ValueError, RecursionError):
            return None

    @abstractmethod
    def events(self, line: str) -> list[Event]: ...

    def saved(self, line: bytes) -> bool:
        """Whether a line of the session's stream goes into its saved file; every line is read either way."""
        return True

    @abstractmethod
    def api_url(self, login: str) -> str: ...

    @abstractmethod
    def login_command(self, device: bool = False) -> list[str]: ...

    @abstractmethod
    def update_command(self) -> str: ...

    @abstractmethod
    def managed(self) -> list[str]: ...

    # the session's token counts, from the AI tool's own log of it (harmonify.ai.session_log); "": none kept
    log_name = ""
    watch: session_log.Watch | None = None

    def log_id(self, ev: dict) -> str:
        """The session id a stream event names (its tool's start event), which names the tool's log; "" otherwise."""
        return ""

    def log_parser(self) -> session_log.ClaudeLog | session_log.CodexLog | None:
        return None

    def log_file(self, session_id: str) -> Path | None:
        """The tool's own log of session `session_id` in the customer's folder; None when there is none."""
        return None

    def left(self) -> dict[str, list[Path]]:
        """One listing of the tool's folder, by name only: every session id it still keeps anything for, with the
        paths named as that session's log (none: only other entries are left), for session_log.recover."""
        return {}

    def forget(self, session_id: str, log: Path) -> None:
        """Deletes what the tool keeps named by session `session_id` beside its log `log` (session_log.recover's last
        resort, once the log is kept); none for a tool that keeps nothing else."""

    def session_started(self, m: Migration, stream: Path) -> None:
        """The session started, writing `stream`: its tool's log of it is read as it grows, its counts kept beside the
        stream marked running, so a hard kill of harmonify (no after_round) leaves them for the report."""
        from harmonify.ai import session_log

        if self.watch is not None:  # an earlier session's, never ended (its process never started)
            self.watch.stop.set()
        if (parser := self.log_parser()) is None:
            return

        def find() -> Path | None:
            sid = session_log.first_id(stream, self.log_id)
            return self.log_file(sid) if sid else None

        self.watch = session_log.Watch(m, stream, session_log.Counter(parser, find))
        self.watch.thread.start()

    def end_counting(self, code: int | str | None) -> Path | None:
        """The session's counts read to its log's end and kept beside its stream (`code` an exit code: it exited by
        itself); returns the tool's log, for session_log.keep. A second call for the same session does nothing."""
        watch, self.watch = self.watch, None
        if watch is None:
            return None
        return watch.end(isinstance(code, int) and not isinstance(code, bool) and code >= 0)

    @abstractmethod
    def after_round(self, m: Migration, started: Started | None, stream: Path, kind: Kind = "migrate",
                    code: int | str | None = None) -> None:
        """Cleans up after an ended process of `kind`'s session. `code`: its exit code when it exited by itself, else
        harmonify's word (timeout, paused, disk, refused, stopped)."""

    @abstractmethod
    def fix(self, text: str) -> str:
        """The known fix for the tool's error text, or ""."""

    @abstractmethod
    def installer(self) -> list[str]: ...

    def prepare_round(self, m: Migration, kind: Kind = "migrate") -> None:
        """Before every round (or inventory pass, `kind`), whatever the backend: what the tool's session needs
        worked out for `m`; it raises its keyed ConfigError when a check refuses. For every tool: the sign-in is the
        one the run started with."""
        self.login_unchanged(m)

    def check_commands(self, m: Migration, kind: Kind, env: dict[str, str]) -> None:
        """Before a session, once its round's values are written: one real call of the agent's tool, run as the AI
        tool runs its commands; ConfigError box.commands_failed when it can't run there (every command of the round
        would fail). Nothing for a tool whose commands harmonify doesn't box."""

    def login_unchanged(self, m: Migration) -> None:
        """The live login read again: another sign-in than `m`'s run started with (a key saved mid-run) is
        never billed without the danger question, which the next start asks. Signed out: the round's own logged-out
        ending says it."""
        from harmonify import config

        login = self.live(fresh=True)
        if login.how and (was := self.login_kind(m)) != login.how:
            raise config.ConfigError.keyed("ai.login_changed", tool=self.tool, old=self.how_words(was),
                                           new=self.how_words(login.how, login.source))

    def round_refusal(self) -> str:
        """The refusal text when the running round's own stream showed it can't go on as harmonify asked; ""
        otherwise (asked every wait step)."""
        return ""

    def round_failure(self) -> str:
        """The ending text when the round that just ended showed the tool itself couldn't run the agent's tools (asked
        after the round's stream was read); "" otherwise."""
        return ""

    def customer_login_text(self) -> str:
        """The only source of the login command customers see: the AI tool's own."""
        return self.login_text

    def how_words(self, kind: str, source: str = "", plan: str = "") -> str:
        """How a run of this tool is billed, for a login kind (ai.how.*)."""
        from harmonify.messages import t

        if kind == "subscription":
            return t("ai.how.subscription", plan=plan.capitalize()) if plan else t("ai.how.subscription_plain")
        if kind == "api_key":
            return t("ai.how.api_key_managed" if source == "managed" else "ai.how.api_key")
        return t(f"ai.how.{kind}", name=self.login_var(kind))

    @abstractmethod
    def models(self) -> tuple[list[Model], str]:
        """The models `harmonify config` offers, the default first ([]: the service has no list), and what to say when
        the tool gave no fresh list, "" when it did."""

    def model_note(self, name: str) -> str:
        """The message key of what `harmonify config` says once model `name` is picked, "" for nothing."""
        return ""

    def _offered(self, listed: list[Model]) -> list[Model]:
        """`listed` with harmonify's own default first, also when the tool doesn't name it."""
        default = DEFAULTS[self.name][0]
        own = next((m for m in listed if m.name == default), Model(default, self.efforts))
        return [replace(own, default=True), *(m for m in listed if m.name != default)]

    @property
    def models_file(self) -> str:
        """In the settings folder: the tool's last fresh model list."""
        return f"{self.name}-models.json"

    def _keep_models(self, models: list[Model]) -> None:
        """The fresh list, for when the tool can't give one (best effort). With its date: an older harmonify reads it."""
        import contextlib
        import datetime

        from harmonify import config

        listed = [{"name": m.name, "efforts": list(m.efforts)} for m in models]

        def keep() -> None:
            config.update_file(self.models_file,
                               lambda data: data.update(date=datetime.date.today().isoformat(), models=listed))

        with contextlib.suppress(config.ConfigError, OSError):
            try:
                keep()
            except config.ConfigError:  # a file that can't be read is only ever this list: written anew
                (config.config_dir() / self.models_file).unlink()
                keep()

    def _kept_models(self) -> tuple[list[Model], str]:
        """models() when the tool gives no list: the last fresh one, else harmonify's default and the `aliases`."""
        from harmonify import config
        from harmonify.messages import t

        try:
            kept = config._load(config.config_file().parent / self.models_file)
        except config.ConfigError:
            kept = {}
        entries = kept.get("models")
        found = [m for e in (entries if isinstance(entries, list) else []) if isinstance(e, dict)
                 and (m := self._listed_model(e.get("name"), e.get("efforts")))]
        return (self._offered(found or [Model(a, self.efforts) for a in self.aliases]),
                t("config.models.not_fetched", tool=self.tool))

    def _listed_model(self, name: object, efforts: object) -> Model | None:
        """An entry of a tool's list, with the efforts harmonify passes; None for one it can't use."""
        from harmonify import config

        own = tuple(x for x in self.efforts if isinstance(efforts, (list, tuple)) and x in efforts)
        return Model(name, own) if isinstance(name, str) and config.MODEL.fullmatch(name) and own else None

    def fit_effort(self, model: Model, effort: str) -> str:
        """`effort` when `model` takes it, else the highest it takes below `effort` (as Claude Code falls back
        itself), else its lowest."""
        if effort in model.efforts or not model.efforts:
            return effort
        rank = self.efforts.index(effort) if effort in self.efforts else len(self.efforts)
        below = [e for e in model.efforts if e in self.efforts and self.efforts.index(e) < rank]
        return below[-1] if below else model.efforts[0]

    def newer_effort(self, effort: str) -> str | None:
        """The next effort above `effort`, None at the top (or for a word the list doesn't hold)."""
        if effort not in self.efforts or effort == self.efforts[-1]:
            return None
        return self.efforts[self.efforts.index(effort) + 1]



def box_ready(m: Migration | None = None, kind: Kind = "migrate", driver: str = "") -> None:
    """No sandbox, no run: the operating system's box starts on this computer, and the sandbox
    of `driver`'s commands (the migration's own AI tool; box.available), else a keyed ConfigError with why and the exact
    fix; with `m`, also the self-check in its data folder (before every AI session, every time)."""
    from harmonify import config
    from harmonify.system import box
    from harmonify.system.box import selfcheck

    got = box.available(driver)
    if not got.ok:
        raise config.ConfigError.keyed("box.unavailable", mechanism=got.mechanism, why=got.why,
                                       fix=got.fix or "update this computer's system")
    if box.links_blocked():  # every HarmonyOS build would fail, and the AI could remove dependencies to get past it
        from harmonify.messages import t

        raise config.ConfigError.keyed("box.unavailable", mechanism=got.mechanism, why=t("box.links_blocked"),
                                       fix=t("box.links_blocked_fix"))
    if m is not None and (leak := selfcheck.run(m.data / f"box-check-{kind}")):  # an inventory pass runs beside a round
        raise config.ConfigError.keyed("box.leaked", mechanism=got.mechanism, what=leak)
    if m is not None:
        _bytecode()


@functools.cache  # once a run: the check alone opens every file, 0.6 s on Windows before each session
def _bytecode() -> None:
    """harmonify's own Python and its libraries compiled now, outside the box: in a box their folders are read only,
    so a module first imported there is compiled again by every command (measured on macOS 26: an hmfy command's
    Python took 155 ms instead of 86). A folder it can't write is left."""
    import compileall
    import contextlib
    import sysconfig

    import harmonify

    for folder in dict.fromkeys((sysconfig.get_paths()["purelib"], str(Path(harmonify.__file__).resolve().parent.parent))):
        with contextlib.suppress(OSError):
            compileall.compile_dir(folder, quiet=2)


def round_box(m: Migration, kind: Kind, main: dict[str, str], check: bool = False) -> box.Policy:
    """The box every Bash command of a round runs in: read only its folder, values file, mailbox, harmonify's program
    and the HarmonyOS tools; writable its scratch folder .harmonify/, the mailbox's requests/ and (a migrate round, as
    Codex's) the whole work folder but ./source. No network: devices, builds and records go through the mailbox. The
    environment is `main`'s, as Claude Code gives each command, with its own home and temp, no proxy, no login key."""
    import contextlib
    import os
    import sys

    from harmonify.system import box
    from harmonify.system import env as system_env

    fix, inventory = kind == "build-fix", kind == "inventory"
    folder = {"build-fix": m.build_copy, "inventory": m.inventory}.get(kind, m.work)
    mail, scratch = m.data / ("relay-build" if fix else "relay"), folder / ".harmonify"
    values = None if inventory else system_env.agent_file(m.data, kind)
    # harmonify's program: every box's (box.program_paths); the HarmonyOS tools: Linux and macOS by the finder
    # (box.made); Windows (no entry outside harmonify's own folders) those harmonify set up, in its root
    ro = [folder] if values is None else [folder, values, mail]
    if sys.platform == "win32":
        from harmonify import config

        with contextlib.suppress(config.ConfigError):
            if (sdk := config.harmonyos_tools_dir()).resolve().is_relative_to(config.windows_root().resolve()):
                ro.append(sdk)
    hidden: tuple[Path, ...] = ()
    if fix:
        from harmonify.android.project import MODULE_OUTPUTS, OUTPUT_DIRS
        from harmonify.migration import build_fix

        hidden = tuple(folder / rel for rel in build_fix.hidden(m))
        for p in hidden:  # made now: Linux hides only what exists when a command's box starts (a build makes the rest)
            if p.name in (*MODULE_OUTPUTS, *OUTPUT_DIRS):
                with contextlib.suppress(OSError):  # a link there: never followed
                    files.make_beneath(folder, p.relative_to(folder))
    hidden += box.private_to_harmonify(m.folder, kind, check)  # harmonify's own folders but the round's, as Codex's
    # the certificate bundles main's environment names (harmonify's own): node warns on every start without its file
    ro += [Path(v) for k in ("NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE") if (v := main.get(k)) and os.path.isabs(v)]
    # its own home and temp folder; zsh's here-documents too (TMPPREFIX: Claude Code sets it beside its temp folder)
    env = box.like_main(main, {"HOME": str(scratch), "TMPDIR": str(scratch / "tmp"), "TMPPREFIX": str(scratch / "tmp/zsh"),
                               **({} if values is None else {"HARMONIFY_AGENT": str(values)})})
    if sys.platform == "win32":  # a home of the box's own, USERPROFILE and AppData too: the real one is unreadable there
        env = box.own_home(scratch, env)
    rw, again = [scratch, mail / "requests"], ()
    # records/ stays out (outside work/): harmonify writes the command log of what it runs for the box
    if inventory:  # its own folder alone, as Codex's pass
        rw = [folder]
    elif not fix:  # the whole work folder, as Codex's round; ./source read-only again, even to a chmod
        rw, again = [folder, *rw], (folder / "source",)
    return box.Policy(ro=tuple(ro), rw=tuple(rw), ro_inside_rw=again, hidden=hidden, env=env, cwd=folder, data=m.data)

_LIVE: dict[str, Login] = {}  # the live login per AI, once per command (Backend.live)


def record(m: Migration) -> dict[str, object]:
    """`m`'s record; {} when it has none (a check's bare folder) or it can't be read."""
    from harmonify import config
    from harmonify.migration import layout

    try:
        return layout.open(m.folder)[1]
    except config.ConfigError:
        return {}


def run_of(record: dict[str, object]) -> dict[str, object]:
    """A migration record's `run`; {} for one without."""
    run = record.get("run")
    return run if isinstance(run, dict) else {}


def numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


# the AIs that have a backend: module and class, imported on use (custom: one of the two tools, by its format)
BACKENDS = {"gpt": ("harmonify.ai.codex", "Codex"), "claude": ("harmonify.ai.claude_code", "ClaudeCode"),
            "custom": ("harmonify.ai.custom", "backend")}
AVAILABLE = tuple(n for n in NAMES if n in BACKENDS)  # what `config ai` accepts


def get(name: str) -> Backend:
    """The backend for an `ai` value (a custom service: the one in the settings); one without a backend is refused,
    naming those that work."""
    import importlib

    from harmonify import config

    if name not in BACKENDS:
        raise config.ConfigError.keyed("config.bad_choice", key="ai", choices=", ".join(AVAILABLE))
    module, cls = BACKENDS[name]
    return getattr(importlib.import_module(module), cls)()


def of(record: dict[str, object]) -> Backend:
    """A migration's backend: its recorded AI (claude for one that recorded none), and for a custom
    service the one its run started with, whatever the settings say now."""
    run = run_of(record)
    ai = run.get("ai")
    return get(ai if isinstance(ai, str) and ai else "claude").for_run(run)


def every() -> list[Backend]:
    """One backend per folder an AI tool keeps sessions in: each tool's own, and harmonify's two for a custom
    service."""
    from harmonify.ai import custom

    return [*(get(name) for name in TOOLS), *(custom.backend({"custom": {"format": f}}) for f in custom.FORMATS)]
