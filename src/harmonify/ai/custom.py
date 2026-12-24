"""Your own AI service: any address that speaks OpenAI's Responses format (Codex drives it) or Anthropic's (Claude
Code drives it), with the customer's own key and model. The key lives only in the OS password store, kept for the one
host it was entered for, and goes to that service alone, from the AI tool's own process or harmonify's own small
requests (`levels`, `_ask`); each tool runs on a folder of harmonify's own, so
the customer's ChatGPT or Claude sign-in never goes to this service."""

from __future__ import annotations

import contextlib
import http.client
import ipaddress
import json
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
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
EFFORT = "custom_effort"  # config.json: the effort level new migrations ask for; "": none sent (the default)
REPORTED = "custom_effort_reported"  # config.json: "<level asked for>=<level the service reported for it>" at the test
EFFORT_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")  # a level as it goes on the AI tool's command line
# OpenRouter's own effort words, lowest to highest: a model listing null for its levels takes every one
GATEWAY_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
CLAUDE_EFFORTS = claude_code.EFFORTS  # Claude Code sends only these; any other word becomes high
LOOKUP = 10  # seconds for the service's model list
# asked one by one when the list has no levels; of these, only what the AI tool can send
PROBED = {"responses": GATEWAY_EFFORTS[1:], "anthropic": CLAUDE_EFFORTS}
MADE_UP = "harmonify-check"  # no service's level: one that names it back only repeats the request
ANSWERED = (200, 400, 422)  # the service judged the request: taken, or refused for what it asks
BUSY = (429, 502, 503, 504, 529)  # 529: Anthropic's "overloaded"
BUSY_PAUSES = (2, 5)  # seconds before asking a busy service again
PROBE = 30  # seconds for one direct request (a local server may load the model first)
LIST_MAX = 16 << 20  # the most of a model list read (a gateway lists hundreds of models)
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
# in Claude Code's environment: no effort level sent. Without it Claude Code sends high when none was chosen; it
# overrides --effort, so only then (measured with 2.1.354)
NO_EFFORT = {"CLAUDE_CODE_EFFORT_LEVEL": "auto"}


@dataclass(frozen=True)
class Service:
    url: str = ""
    format: str = ""  # one of FORMATS; "": none chosen (a reset setting)
    model: str = ""
    key: bool = False  # it has a key (in the password store, never here)
    images: bool = True  # False: the customer accepted a model that didn't read the test picture
    reported: str = ""  # the effort level the service itself reported at the test; "": it reports none

    @property
    def host(self) -> str:
        return urlsplit(self.url).hostname or ""

    @property
    def ready(self) -> bool:
        return bool(self.host and self.model and self.format in FORMATS)

    def record(self) -> dict[str, object]:
        """What a migration's run record keeps beside its model: the service it started with, never the key."""
        return {"url": self.url, "format": self.format, "key": self.key, "images": self.images,
                **({"reported": self.reported} if self.reported else {})}


@dataclass(frozen=True)
class Tried:
    """A test's outcome: `why` "" when a run can start; `images` False when the answer lacked the picture's digits
    (read wrong, or never seen: harmonify can't tell which); `rejected` when the service refused the effort level."""
    why: str = ""
    images: bool = True
    rejected: bool = False


@dataclass(frozen=True)
class Levels:
    """The effort levels a service has for a model, in its order: `known` False when harmonify can't tell; known with
    no `words`, the model takes no effort level. `default`: the service's own, when it says. `probed`: found by asking
    for each one (`probe`), so the service has reported every one of them back. `failed`: a request got no usable
    answer, so levels may be missing."""
    known: bool = False
    words: tuple[str, ...] = ()
    default: str = ""
    probed: bool = False
    failed: bool = False


def parse_levels(body: object, model: str) -> Levels:
    """The levels a service's model list (`{"data": [{"id": ...}]}`) gives `model`, from the first of the shapes the
    services publish: `reasoning.supported_efforts` (OpenRouter; null: every one of its GATEWAY_EFFORTS),
    `effort.supported_levels` (DeepSeek) or `capabilities.effort` (Anthropic: each level marked supported). Anything
    else: not known."""
    data = body.get("data") if isinstance(body, dict) else None
    entry = next((e for e in data if isinstance(e, dict) and e.get("id") == model), None) if isinstance(data, list) else None
    if entry is None:
        return Levels()

    def word(v: object) -> str:
        return v if isinstance(v, str) and EFFORT_WORD.fullmatch(v) else ""

    def listed(levels: object, default: object) -> Levels | None:
        if not isinstance(levels, list) or not all(word(v) for v in levels):
            return None
        return Levels(True, tuple(dict.fromkeys(map(str, levels))), word(default))

    reasoning, effort = entry.get("reasoning"), entry.get("effort")
    caps = entry.get("capabilities")
    if isinstance(reasoning, dict) and reasoning.get("supported_efforts", "") is None:
        return Levels(True, GATEWAY_EFFORTS, word(reasoning.get("default_effort")))
    for found in (listed(reasoning.get("supported_efforts"), reasoning.get("default_effort"))
                  if isinstance(reasoning, dict) else None,
                  listed(effort.get("supported_levels"), effort.get("default_level")) if isinstance(effort, dict) else None):
        if found is not None:
            return found
    marked = caps.get("effort") if isinstance(caps, dict) else None
    if isinstance(marked, dict):
        if marked.get("supported") is False:
            return Levels(True)
        words = tuple(k for k, v in marked.items() if isinstance(v, dict) and v.get("supported") is True and word(k))
        # Anthropic gives them by the alphabet: lowest to highest instead
        words = tuple(sorted(words, key=lambda w: GATEWAY_EFFORTS.index(w) if w in GATEWAY_EFFORTS else len(GATEWAY_EFFORTS)))
        if words:
            return Levels(True, words)
    return Levels()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is refused: the key goes to the service's own address alone."""
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def levels(service: Service, key: str) -> Levels:
    """The model's levels from the service's own model list, on its address (where the AI tool sends its requests:
    `/models` beside Codex's `/responses`, `/v1/models` beside Claude Code's `/v1/messages`), with the same key;
    after the consent only. A refusal, a timeout or an answer harmonify can't read: not known; `failed` when the
    service may answer another time (it can't be reached, or is busy)."""
    from harmonify.system import bounded, network

    anthropic = service.format == "anthropic"
    # Anthropic's list comes in pages of 20 unless asked for its most, 1000
    req = urllib.request.Request(service.url + ("/v1/models?limit=1000" if anthropic else "/models"),
                                 headers={"Accept": "application/json",
                                          **({"anthropic-version": "2023-06-01"} if anthropic else {})})
    if key:
        req.add_unredirected_header("Authorization", f"Bearer {key}")

    def read() -> bytes:
        with network.urlopen(req, LOOKUP, _NoRedirect()) as r:
            return r.read(LIST_MAX + 1)

    try:
        got = bounded(read, LOOKUP)  # urlopen's own timeout leaves out the DNS lookup
        if len(got) > LIST_MAX:
            return Levels()
        return parse_levels(json.loads(got), service.model)
    except urllib.error.HTTPError as e:
        e.close()
        return Levels(failed=e.code in (500, *BUSY))
    except (OSError, http.client.HTTPException):  # a TimeoutError is an OSError
        return Levels(failed=True)
    except (ValueError, RecursionError):
        return Levels()


def _ask(service: Service, key: str, effort: str) -> tuple[int, str]:
    """One tiny direct request at `effort` ("": none sent): the HTTP status (0: no answer) and the effort level the
    response itself names ("": none). It holds no project data; a redirect is refused, as in `levels`."""
    from harmonify.system import bounded, network

    body: dict[str, object]
    if service.format == "anthropic":
        path = "/v1/messages"
        body = {"model": service.model, "max_tokens": 16, "messages": [{"role": "user", "content": "hi"}],
                **({"output_config": {"effort": effort}} if effort else {})}
    else:
        path = "/responses"
        body = {"model": service.model, "max_output_tokens": 16, "input": "hi", "store": False,
                **({"reasoning": {"effort": effort}} if effort else {})}
    req = urllib.request.Request(service.url + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Accept": "application/json", "Content-Type": "application/json",
                                          **({"anthropic-version": "2023-06-01"} if service.format == "anthropic" else {})})
    if key:
        req.add_unredirected_header("Authorization", f"Bearer {key}")

    def read() -> tuple[int, bytes]:
        with network.urlopen(req, PROBE, _NoRedirect()) as r:
            return r.status, r.read(LIST_MAX)

    try:
        status, got = bounded(read, PROBE)
    except urllib.error.HTTPError as e:
        e.close()
        return e.code, ""
    except (OSError, ValueError, http.client.HTTPException, TimeoutError):
        return 0, ""
    try:
        answer = json.loads(got)
    except (ValueError, RecursionError):
        return status, ""
    for name in ("reasoning", "output_config"):  # the request's own field, given back by the service
        part = answer.get(name) if isinstance(answer, dict) else None
        if isinstance(part, dict) and isinstance(v := part.get("effort"), str) and EFFORT_WORD.fullmatch(v):
            return status, v
    return status, ""


def reported(service: Service, key: str, effort: str) -> str:
    """The effort level the service reports for a request as the AI tool sends it at `effort` ("": it reports none).
    Read from a direct request for both tools: Codex keeps the service's own value to itself."""
    return _ask(service, key, effort)[1]


def probe(service: Service, key: str) -> Levels:
    """The levels of a service whose model list has none, after the consent: one tiny request with no level,
    one at a made-up level, then one per level. A level counts only when the response names that same level:
    an HTTP 200 alone also comes from a service that maps it to another. A service that names the made-up one, or
    names none when none was sent, only repeats the request, so its answers tell nothing: not known (DeepSeek refuses
    the made-up one and gives back every word it maps). `failed`: some request got no usable answer."""
    status, default = _patient(service, key, "")
    if status not in ANSWERED:  # no answer, a refused key, an unknown model: the test says which
        return Levels(failed=True)
    if not default:
        return Levels()
    judged, said = _patient(service, key, MADE_UP)
    if judged not in ANSWERED:  # whether it only repeats the request stays open: no answer of it can be trusted
        return Levels(failed=True)
    if said == MADE_UP:
        return Levels()
    words = PROBED[service.format]
    got: dict[str, tuple[int, str]] = {}
    todo = list(reversed(words))

    def work() -> None:
        while True:
            try:
                word = todo.pop()
            except IndexError:
                return
            got[word] = _patient(service, key, word)

    # daemon threads, not a pool: Ctrl+C never waits for the requests under way, and no further one is sent
    threads = [threading.Thread(target=work, daemon=True) for _ in range(3)]
    try:
        for th in threads:
            th.start()
        for th in threads:
            th.join()
    finally:
        todo.clear()
    found = tuple(w for w in words if got.get(w, (0, ""))[1] == w)
    failed = any(got.get(w, (0, ""))[0] not in ANSWERED for w in words)
    return Levels(bool(found or default), found, default, probed=True, failed=failed)


def _patient(service: Service, key: str, effort: str) -> tuple[int, str]:
    """`_ask`, again after a pause while the service is busy: a rate limit is no refusal of the level."""
    for pause in BUSY_PAUSES:
        status, said = _ask(service, key, effort)
        if status not in BUSY:
            return status, said
        time.sleep(pause)
    return _ask(service, key, effort)


def effort_words(effort: str, reported: str = "") -> str:
    """A requested effort level as the customer sees it, with the level the service reported when it used another;
    none requested: the service's default, with its level when the service reported one."""
    if not effort:
        return t("custom.effort.is_default_now", now=reported) if reported else t("custom.effort.is_default")
    return t("custom.effort.used", effort=effort, used=reported) if reported not in ("", effort) else effort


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
    asked, _, said = config.value(REPORTED).partition("=")
    return replace(s, key=bool(s.host) and config.value(KEY_HOST) == s.host, images=config.value(IMAGES) != "no",
                   reported=said if asked == saved_effort() else "")  # a level reset since: said of another one


def saved_effort() -> str:
    """The effort level saved with the service ("": none, the default)."""
    return config.value(EFFORT)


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
                c.get("key") is True, c.get("images") is not False,  # type: ignore[union-attr]
                str(c.get("reported") or ""))  # type: ignore[union-attr]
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


def save(service: Service, key: str | None, effort: str = "") -> None:
    """Saves a tested service and the effort level it was tested with ("": none): the key first (None keeps the
    stored one, "" deletes it), stored with its host, then the settings in one write. A kill or a refused store write
    in between leaves the old settings: with their own key still, or with one whose stored host refuses the read
    (asked again), never a key sent to another host."""
    from harmonify.system import secret_store

    if key:
        secret_store.put(SECRET, f"{service.host}\n{key}")
    elif key == "":
        secret_store.delete(SECRET)

    def change(data: dict[str, object]) -> None:
        data.update(custom_url=service.url, custom_format=service.format, custom_model=service.model)
        data[IMAGES] = "yes" if service.images else "no"
        if effort:
            data[EFFORT] = effort
        else:
            data.pop(EFFORT, None)
        if service.reported:
            data[REPORTED] = f"{effort}={service.reported}"
        else:
            data.pop(REPORTED, None)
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
        if s.key and (_trying is None or _trying[0] != s) and config.value(KEY_HOST) != s.host:
            raise config.ConfigError.keyed("ai.custom.other_host", host=s.host)
        return Login(True, "api_key", source="custom")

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
        return (_patient(self.service, key, effort)[0] in (400, 422)
                and _patient(self.service, key, "")[0] == 200)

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
