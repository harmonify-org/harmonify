"""What the customer's own AI service says about its model, asked directly with harmonify's own small requests (never a
project's data) after the consent for its host: the effort levels, from its model list or by asking for each, and how
long a conversation it takes, from the list."""

from __future__ import annotations

import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from harmonify.ai import claude_code
from harmonify.ai.custom.service import Service, key_of
from harmonify.messages import t
from harmonify.migration import log

LOG = log.logger("codex")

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
# a list's names for the model's context window and for its longest answer, in the entry or its `top_provider`
SIZES = ("context_length", "context_window", "max_input_tokens", "max_model_len", "context_size")
ANSWERS = ("max_output_tokens", "max_completion_tokens", "max_output_length")
# where a session's history is shortened at the latest, in tokens, however large the model: near where Claude Code
# does on Anthropic's own 1M models. Every request sends the history again, so a longer one costs more
COMPACT_AT = 400_000
# the least: a session needs up to 27,000 tokens right after a compaction and up to 23,000 for one step (measured), so
# below this it would only be shortened again and again
COMPACT_LEAST = 50_000
# the room under what a service takes: the step that passes the point, and the next one, which the request that shortens
# the history still holds. 99.9% of 106,000 measured steps are under 16,000 tokens
TWO_STEPS = 32_000
# Claude Code keeps the room for its own answer and only some 1,000 tokens more: this much is taken off the size it gets
CLAUDE_SPARE = 8_000
# a smaller size is taken as none: a session of Claude Code holds 36,000 to 44,000 tokens right after a compaction, so it
# would be full again at once and give up, also where the list is wrong. With no size it compacts after a refusal
CLAUDE_LEAST = 100_000
# the room a service keeps for the answer when a request names none, and Codex never does: the largest default found
# (DeepSeek at its highest effort, Kimi K3). A service that counts it in the window refuses that much earlier
ANSWER_ROOM = 131_072
UNLISTED = 262_144  # the size taken for a model whose list gives none: most that read pictures have at least this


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


def below(takes: int) -> int:
    """Where a session is shortened on a service that takes requests of up to `takes` tokens."""
    return max(COMPACT_LEAST, min(COMPACT_AT, takes - max(takes // 10, TWO_STEPS)))


@dataclass(frozen=True)
class Limits:
    """How long a conversation the model takes, in tokens, as its service's list says; 0: it doesn't."""
    size: int = 0  # the context window
    answer: int = 0  # the longest answer

    def compact_at(self) -> int:
        """Where a session is shortened before the service refuses it, when its requests name no answer length: the
        room for the answer is the longest one listed, at most ANSWER_ROOM and half the window."""
        size, answer = (self.size, self.answer) if self.size else (UNLISTED, 0)
        room = min(answer or ANSWER_ROOM, ANSWER_ROOM, size // 2)
        return below(size - room)


def _entry(body: object, model: str) -> dict[str, object]:
    """`model`'s entry in a service's model list (`{"data": [{"id": ...}]}`), {} for none."""
    data = body.get("data") if isinstance(body, dict) else None
    return next((e for e in data if isinstance(e, dict) and e.get("id") == model), {}) if isinstance(data, list) else {}


def parse_limits(body: object, model: str) -> Limits:
    """The limits a service's model list gives `model`: the smallest size and the longest answer it names."""
    entry = _entry(body, model)
    top = entry.get("top_provider")
    parts = (entry, top if isinstance(top, dict) else {})

    def named(names: tuple[str, ...]) -> list[int]:
        return [v for p in parts for n in names if type(v := p.get(n)) is int and v >= 1000]  # less: not in tokens

    return Limits(min(named(SIZES), default=0), max(named(ANSWERS), default=0))


def parse_levels(body: object, model: str) -> Levels:
    """The levels a service's model list gives `model`, from the first of the shapes the services publish:
    `reasoning.supported_efforts` (OpenRouter; null: every one of its GATEWAY_EFFORTS), `effort.supported_levels`
    (DeepSeek) or `capabilities.effort` (Anthropic: each level marked supported). Anything else: not known."""
    entry = _entry(body, model)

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


def _listed(service: Service, key: str) -> tuple[object, bool]:
    """The service's own model list, on its address (where the AI tool sends its requests: `/models` beside Codex's
    `/responses`, `/v1/models` beside Claude Code's `/v1/messages`), with the same key; after the consent only. A
    refusal, a timeout or an answer harmonify can't read: None, and whether the service may answer another time (it
    can't be reached, or is busy)."""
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
        return (None if len(got) > LIST_MAX else json.loads(got)), False
    except urllib.error.HTTPError as e:
        e.close()
        return None, e.code in (500, *BUSY)
    except (OSError, http.client.HTTPException):  # a TimeoutError is an OSError
        return None, True
    except (ValueError, RecursionError):
        return None, False


def levels(service: Service, key: str) -> Levels:
    """The model's levels from the service's list; not known when it has none, `failed` when it may have another time."""
    body, failed = _listed(service, key)
    return Levels(failed=True) if failed else parse_levels(body, service.model)


_LIMITS: dict[tuple[str, str], Limits] = {}  # by address and model: read once per command


def limits(service: Service) -> Limits:
    """The model's limits from the service's list, read once per command (again while the service doesn't answer)."""
    known = _LIMITS.get(at := (service.url, service.model))
    if known is None:
        body, failed = _listed(service, key_of(service))
        known = parse_limits(body, service.model)
        LOG.info(f"the AI service's list gives {service.model} {known.size or 'no'} tokens and answers of up to "
                 f"{known.answer or 'no'}{' (it did not answer)' if failed else ''}")
        if not failed:
            _LIMITS[at] = known
    return known


def _ask(service: Service, key: str, effort: str) -> tuple[int, str]:
    """One tiny direct request at `effort` ("": none sent): the HTTP status (0: no answer) and the effort level the
    response itself names ("": none). It holds no project data; a redirect is refused, as in `_listed`."""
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
    status, default = patient(service, key, "")
    if status not in ANSWERED:  # no answer, a refused key, an unknown model: the test says which
        return Levels(failed=True)
    if not default:
        return Levels()
    judged, said = patient(service, key, MADE_UP)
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
            got[word] = patient(service, key, word)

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


def patient(service: Service, key: str, effort: str) -> tuple[int, str]:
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
