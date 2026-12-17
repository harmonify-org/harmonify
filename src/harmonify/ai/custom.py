"""Your own AI service: any address that speaks OpenAI's Responses format (Codex drives it) or Anthropic's (Claude
Code drives it), with the customer's own key and model. The key lives only in the OS password store, kept for the one
host it was entered for, and reaches only the AI tool's own process; each tool runs on a folder of harmonify's own, so
the customer's ChatGPT or Claude sign-in never goes to this service."""

from __future__ import annotations

import contextlib
import ipaddress
import re
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from harmonify import config
from harmonify.ai import claude_code, codex
from harmonify.ai.backend import (
    CUSTOM_KEY_VAR, AccountError, Ended, Event, Kind, Login, Model, Started, ToolResult, ToolUse,
)
from harmonify.messages import t

if TYPE_CHECKING:
    from harmonify.migration.layout import Migration

FORMATS = ("responses", "anthropic")  # the two formats the AI tools speak; Codex dropped Chat Completions (0.167.0)
SECRET = "custom-ai-key"  # the key's name in the password store
KEY_HOST = "custom_key_host"  # config.json: the host the stored key was entered for; never sent to another
IMAGES = "custom_images"  # config.json: "no" once the customer accepted a model that didn't read the test picture
PROVIDER = "harmonify-custom"  # Codex's id for the service (its `model_provider`)
NO_KEY = "no-key"  # Claude Code starts no session without a sign-in: a service without a key gets this placeholder
CHECK = Path(__file__).with_name("custom-check.png")  # the test picture: these digits and nothing else
DIGITS = "4815"
PROMPT = ("Open the picture check.png in this folder with your tool for viewing a file or an image, then reply with "
          "only the digits written in it.")
TIMEOUT = 180  # the whole test session
# Codex's own words for a service's HTTP answer (never the service's): what each means for a customer's own key
STATUS = ((re.compile(r"unexpected status 40[13]\b"), "logged-out"), (re.compile(r"unexpected status 404\b"), "model-unavailable"),
          (re.compile(r"unexpected status 402\b"), "credit"),
          (re.compile(r"exceeded retry limit, last status: 429\b"), "usage-limit"))


@dataclass(frozen=True)
class Service:
    url: str = ""
    format: str = ""  # one of FORMATS; "": none chosen (a reset setting)
    model: str = ""
    key: bool = False  # it has a key (in the password store, never here)
    images: bool = True  # False: the customer accepted a model that didn't read the test picture

    @property
    def host(self) -> str:
        return urlsplit(self.url).hostname or ""

    @property
    def ready(self) -> bool:
        return bool(self.host and self.model and self.format in FORMATS)

    def record(self) -> dict[str, object]:
        """What a migration's run record keeps beside its model: the service it started with, never the key."""
        return {"url": self.url, "format": self.format, "key": self.key, "images": self.images}


@dataclass(frozen=True)
class Tried:
    """A test's outcome: `why` "" when a run can start; `images` False when the answer lacked the picture's digits
    (read wrong, or never seen: harmonify can't tell which)."""
    why: str = ""
    images: bool = True


_trying: tuple[Service, str] | None = None  # the service and key being set up, before anything is saved (`trying`)
_pinned: Service | None = None  # a continued migration's own service (`pin`)


def check_url(raw: str) -> str:
    """The address as saved: https, or http only to this computer or a private network (a key over plain http to the
    internet could be read on the way). The path is kept as entered; no login, query or fragment in it."""
    url = raw.strip().rstrip("/")
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        local = (ip := ipaddress.ip_address(host)).is_private or ip.is_loopback or ip.is_link_local
    except ValueError:  # a name could lead anywhere: only this computer's own
        local = host == "localhost"
    if (parts.scheme not in ("https", "http") or not host or parts.username is not None or parts.query or parts.fragment
            or not config.MODEL.fullmatch(host) or re.search(r"\s", url)):
        raise config.ConfigError.keyed("ai.custom.bad_url")
    if parts.scheme == "http" and not local:
        raise config.ConfigError.keyed("ai.custom.http")
    return url


def saved() -> Service:
    """The service in the settings; an unfinished one isn't `ready`."""
    url, fmt, model = (config.value(f"custom_{k}") for k in ("url", "format", "model"))
    s = Service(url, fmt, model)
    return replace(s, key=bool(s.host) and config.value(KEY_HOST) == s.host, images=config.value(IMAGES) != "no")


def current() -> Service:
    """The service `backend()` is for: the one being set up, else a continued migration's own (`pin`), else the
    settings'."""
    return _trying[0] if _trying is not None else _pinned or saved()


def pin(service: Service) -> None:
    """A continued migration's own service is the custom service for the rest of this command: its checks, consent
    and run settings are that service's, whatever the settings say now."""
    global _pinned
    _pinned = service


def of_run(run: dict[str, object]) -> Service:
    """The service a migration's run record names: a continue uses exactly it, whatever the settings say now. A key
    entered for its host since (a run that started without one) is its key too."""
    c = run.get("custom") if isinstance(run.get("custom"), dict) else {}
    s = Service(str(c.get("url") or ""), str(c.get("format") or ""), str(run.get("model") or ""),  # type: ignore[union-attr]
                c.get("key") is True, c.get("images") is not False)  # type: ignore[union-attr]
    return replace(s, key=s.key or bool(s.host) and config.value(KEY_HOST) == s.host)


@contextlib.contextmanager
def trying(service: Service, key: str) -> Iterator[None]:
    """`service` with `key` is the custom service for the block (its consent and test), with nothing saved yet."""
    global _trying
    _trying = (service, key)
    try:
        yield
    finally:
        _trying = None


def save(service: Service, key: str | None) -> None:
    """Saves a tested service: the key first (None keeps the stored one, "" deletes it), stored with its host, then
    the settings in one write. A kill or a refused store write in between leaves the old settings: with their own key
    still, or with one whose stored host refuses the read (asked again), never a key sent to another host."""
    from harmonify.system import secret_store

    if key:
        secret_store.put(SECRET, f"{service.host}\n{key}")
    elif key == "":
        secret_store.delete(SECRET)

    def change(data: dict[str, object]) -> None:
        data.update(custom_url=service.url, custom_format=service.format, custom_model=service.model)
        data[IMAGES] = "yes" if service.images else "no"
        if service.key:
            data[KEY_HOST] = service.host
        else:
            data.pop(KEY_HOST, None)

    config.update(change)


def forget_key() -> None:
    """`harmonify config reset custom_key`: the stored key deleted, and the settings no longer name one."""
    from harmonify.system import secret_store

    config.update(lambda data: data.pop(KEY_HOST, None))
    secret_store.delete(SECRET)


def stored_key(host: str) -> str:
    """The stored key when it was entered for `host` ("" when there is none); one kept for another host is refused.
    The store's entry holds the host with the key, so the two are never read apart."""
    from harmonify.system import secret_store

    if config.value(KEY_HOST) != host:
        raise config.ConfigError.keyed("ai.custom.other_host", host=host)
    try:
        kept, _, key = (secret_store.get(SECRET) or "").partition("\n")
    except secret_store.SecretStoreError as e:
        raise config.ConfigError.keyed("ai.custom.key_unreadable", why=str(e)) from None
    if key and kept != host:
        raise config.ConfigError.keyed("ai.custom.other_host", host=host)
    return key


def key_of(service: Service) -> str:
    """`service`'s key, from the password store, for the AI tool's own process alone: "" for a service without one.
    The stored key is for one host: a service on another host (a migration started before the settings changed) is
    refused, never sent it. It joins the active mask as it is read."""
    from harmonify import masking

    if not service.key:
        return ""
    if _trying is not None and _trying[0] == service:
        key = _trying[1]
    else:
        key = stored_key(service.host)
    if not key:
        raise config.ConfigError.keyed("ai.custom.key_missing", host=service.host)
    masking.active().add("secret.what.api_key", key, "ai", provider=service.host)
    return key


class _Account:
    """What a custom service's backend is, whichever tool drives it."""
    name = "custom"
    login_text = "harmonify config ai"
    service: Service
    tool: str

    @property
    def provider(self) -> str:
        return self.service.host or t("config.value.custom")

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
        if s.key and (_trying is None or _trying[0] != s) and config.value(KEY_HOST) != s.host:
            raise config.ConfigError.keyed("ai.custom.other_host", host=s.host)
        return Login(True, "api_key", source="custom")

    def how_words(self, kind: str, source: str = "", plan: str = "") -> str:
        return t("ai.how.custom", model=self.service.model or "?", host=self.service.host or "?")

    def models(self) -> tuple[list[Model], str]:
        return [], ""

    def api_url(self, login: str) -> str:
        return self.service.url

    def try_out(self) -> Tried:
        """One small session of the real tool against the service, with no project data (ConfigError: the tool or
        its sandbox refused before anything was sent)."""
        from harmonify import masking

        events, viewed, said = self._test()  # type: ignore[attr-defined]
        said = masking.active().text(" ".join(said.split()))[:300]
        account = next((e.kind for e in events if isinstance(e, AccountError)), "")
        end = next((e for e in reversed(events) if isinstance(e, Ended)), None)
        host, model = self.service.host, self.service.model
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

    def effort_args(self, effort: str) -> list[str]:
        return []  # Codex's effort words are OpenAI's: another service may refuse them

    def events(self, line: str) -> list[Event]:
        out = super().events(line)
        if any(isinstance(e, AccountError) for e in out):
            return out
        for i, e in enumerate(out):
            if isinstance(e, Ended) and not e.ok and (kind := next((k for p, k in STATUS if p.search(e.text)), "")):
                return [*out[:i], AccountError(kind, e.text), *out[i:]]  # type: ignore[arg-type]
        return out

    def _test(self) -> tuple[list[Event], bool, str]:
        """A read-only session in harmonify's own check folder, in the sandbox a feature-list pass runs in, with no
        command tool: the model can only view the picture."""
        folder = codex.check_dir()
        shutil.copyfile(CHECK, folder / "check.png")
        self.prepare_round(None, "inventory")  # type: ignore[arg-type]
        lim, head = self._exec(None, self.service.model, "", "inventory")  # type: ignore[arg-type]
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

    def command(self, m: Migration, model: str, effort: str, kind: Kind = "migrate", note: str = "",
                unit: str = "", prompt: str = "") -> list[str]:
        return _no_effort(super().command(m, model, effort, kind, note, unit, prompt))

    def inventory_command(self, m: Migration, model: str, effort: str, prompt: str, goal: str = "INVENTORY-GOAL.md",
                          answers: str = "answer.json", unit: str = "") -> list[str]:
        return _no_effort(super().inventory_command(m, model, effort, prompt, goal, answers, unit))

    def _test(self) -> tuple[list[Event], bool, str]:
        """A session whose only tool is Read, allowed in the test's own folder alone: no command can run."""
        import json

        folder = _folder()
        settings = folder / "settings.json"
        settings.write_text(json.dumps({"permissions": {"allow": [f"Read({claude_code.rule_path(folder)}/**)"],
                                                        "deny": []}}), encoding="utf-8")
        argv = [str(self.program() or "claude"), "-p", PROMPT, "--model", self.service.model, "--output-format",
                "stream-json", "--verbose", "--disable-slash-commands", "--setting-sources", "", "--settings",
                str(settings), "--strict-mcp-config", "--permission-mode", "dontAsk", "--tools", "Read"]
        # one retry: Claude Code 2.1.319 retried a refused key (401) past the test's whole time, so a wrong key
        # read as "no answer"; capped, it ends at once with the service's refusal
        out, err = _session(argv, self.env(None) | {"CLAUDE_CODE_MAX_RETRIES": "1"}, folder)
        events = [e for line in out.splitlines() for e in self.events(line)]
        for e in events:  # what Claude Code kept for the session in harmonify's own folder for it
            if isinstance(e, Started) and claude_code.UUID.fullmatch(e.session_id):
                claude_code.forget(e.session_id, claude_code._folders(e.session_id, self.home()), self.home())
        # the model's own Read of the test's picture, answered with the picture (never a refused or failed read)
        reads = {e.id for e in events if isinstance(e, ToolUse) and e.name == "Read"
                 and any(p.endswith("check.png") for p in e.paths)}
        viewed = any(isinstance(e, ToolResult) and e.id in reads and not e.error for e in events)
        return events, viewed, next((e.text for e in reversed(events) if isinstance(e, Ended) and not e.ok), err)


def _no_effort(argv: list[str]) -> list[str]:
    """Without `--effort <word>`: Claude Code's effort words are Anthropic's, left to the tool's own default."""
    i = argv.index("--effort")
    return argv[:i] + argv[i + 2:]


def backend(run: dict[str, object] | None = None) -> CustomCodex | CustomClaude:
    """The backend of the custom service: a migration's own (`run`, its record's) or the one in the settings."""
    service = of_run(run) if run is not None else current()
    return CustomClaude(service) if service.format == "anthropic" else CustomCodex(service)  # none chosen: not ready
