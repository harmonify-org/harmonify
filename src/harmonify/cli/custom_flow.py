"""The questions that set up the customer's own AI service (setup's AI step and `harmonify config`'s AI tab): the kind
of address, the address, the model and the key; then the consent for that host and a test through the real AI tool.
Nothing is saved before the test passed, so a change that fails keeps the service that worked, and nothing is sent to
a host before its consent."""

from __future__ import annotations

from dataclasses import replace

from harmonify import config, consent, terminal
from harmonify.ai import custom
from harmonify.messages import t


def _asked(old: custom.Service) -> tuple[custom.Service, str | None] | None:
    """The service as answered (Enter keeps each saved answer) and its key: a typed one, "" for none, None to keep the
    stored one (offered only for the host it was entered for). None on Esc."""
    labels = [t(f"config.value.{f}") for f in custom.FORMATS]
    i = terminal.menu(t("custom.format.ask"), labels,
                      default=custom.FORMATS.index(old.format) if old.format in custom.FORMATS else 0,
                      why=[t("custom.format.why")], more=t("custom.format.more"))
    if i is None:
        return None
    fmt = custom.FORMATS[i]
    while True:
        raw = terminal.text(t("custom.url.ask"), default=old.url, esc_cancels=True, why=[t(f"custom.url.why.{fmt}")])
        if not raw:
            return None
        try:
            url = custom.check_url(raw)
            break
        except config.ConfigError as e:
            terminal.note(terminal.error_text(e), err=True)
    model = terminal.text(t("custom.model.ask"), default=old.model, esc_cancels=True, why=[t("custom.model.why")])
    if not model:
        return None
    if not config.MODEL.fullmatch(model := model.strip()):
        terminal.note(t("config.bad_model", key="custom_model"), err=True)
        return None
    service = custom.Service(url, fmt, model)
    kept = old.key and old.host == service.host
    options = [*([t("custom.key.keep")] if kept else []), t("custom.key.enter"), t("custom.key.none")]
    i = terminal.menu(t("custom.key.ask", host=service.host), options, why=[t("custom.key.why")])
    if i is None:
        return None
    if options[i] == t("custom.key.keep"):
        return replace(service, key=True), None
    if options[i] == t("custom.key.none"):
        return service, ""
    key = terminal.secret(t("custom.key.type"), esc_cancels=True)
    return (replace(service, key=True), key.strip()) if key and key.strip() else None


def _tested(service: custom.Service, key: str) -> custom.Service | None:
    """`service` once its tool is there, its host has the consent and the test passed; a model that didn't read the
    picture only with the customer's explicit yes. None when a step stopped: nothing was saved."""
    from harmonify.setup import ai as setup_ai

    with custom.trying(service, key):
        b = custom.backend()
        if b.program() is None and not setup_ai._install(b):
            return None
        provider = b.consent_id
        if not consent.given(provider, "consent"):
            if not consent.ask_setup(provider, "consent"):
                terminal.note(t("custom.consent.no", host=service.host), err=True)
                return None
            path = consent.save_shown(provider, "consent")  # before the record: a recorded yes always has its text
            consent.record(provider, "consent")
            terminal.note(t("setup.consent.saved", path=terminal.short_path(path)))
        while True:
            terminal.page([t("custom.test.running", host=service.host, tool=b.tool)], keep_notes=True)
            try:
                tried = b.try_out()
            except config.ConfigError as e:
                tried = custom.Tried(terminal.error_text(e))
            if not tried.why:
                break
            terminal.note(tried.why, err=True)
            if terminal.menu(t("custom.test.failed"), [t("setup.ai.retry"), t("custom.test.stop")]) != 0:
                return None
    if tried.images:
        return service
    yes = terminal.confirm(t("custom.images.ask", model=service.model), default=None, yes=t("custom.images.yes"),
                           warn=[t("custom.images.warn.checks"), t("custom.images.warn.quality")])
    return replace(service, images=False) if yes else None


def run() -> bool:
    """The whole flow; True when a tested service was saved. Esc or a failed step changes nothing."""
    terminal.require_terminal("config custom_url")
    config.refuse_if_running("custom_url")
    old = custom.saved()
    if (answered := _asked(old)) is None:
        return False
    service, key = answered
    # "keep the saved key": read now, and only when it is still the one entered for this host
    if (tested := _tested(service, custom.stored_key(service.host) if key is None else key)) is None:
        terminal.note(t("custom.unchanged"), err=True)
        return False
    from harmonify.migration import index
    from harmonify.system import secret_store

    try:
        # a migration that started while the questions were open reads the one stored key: never replaced under it
        with index.shared("config custom_url"):
            custom.save(tested, key)
    except secret_store.SecretStoreError as e:  # the password store refused (a cancelled Keychain prompt)
        terminal.note(str(e), err=True)
        terminal.note(t("custom.unchanged"), err=True)
        return False
    terminal.note(t("custom.saved", model=tested.model, host=tested.host))
    return True
