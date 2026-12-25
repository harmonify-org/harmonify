"""The customer's own AI service as they entered it: its address, format, model and effort level in the settings, its
key in the OS password store with the one host it was entered for, and which service a command is about: the one being
set up (`trying`), a continued migration's own (`pin`), else the settings'."""

from __future__ import annotations

import contextlib
import ipaddress
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from harmonify import config

FORMATS = ("responses", "anthropic")  # the two formats the AI tools speak; Codex dropped Chat Completions (0.167.0)
SECRET = "custom-ai-key"  # the key's name in the password store
KEY_HOST = "custom_key_host"  # config.json: the host the stored key was entered for; never sent to another
IMAGES = "custom_images"  # config.json: "no" once the customer accepted a model that didn't read the test picture
EFFORT = "custom_effort"  # config.json: the effort level new migrations ask for; "": none sent (the default)
REPORTED = "custom_effort_reported"  # config.json: "<level asked for>=<level the service reported for it>" at the test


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


def kept_elsewhere(service: Service) -> bool:
    """`service` has a key, and the settings name another host for the stored one (one being typed in is no stored one)."""
    return service.key and (_trying is None or _trying[0] != service) and config.value(KEY_HOST) != service.host
