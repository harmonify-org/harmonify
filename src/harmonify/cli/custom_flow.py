"""The questions that set up the customer's own AI service (setup's AI step and `harmonify config`'s AI tab): the kind
of address, the address, the model and the key; then the consent for that host, the effort level (from the levels the
service lists for the model, or reports back when asked for each) and a test through the real AI tool at that level. Nothing is saved before the test
passed, so a change that fails keeps the service that worked, and nothing is sent to a host before its consent."""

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


def _effort(service: custom.Service, levels: custom.Levels, was: str) -> str | None:
    """The effort level to ask for ("": none, the service's default), among those found that the AI tool can send.
    `was`: the answer offered first. Asked nothing, with a line saying so, when none was found (no line for a model
    its list gives no levels); the service not answering keeps `was`. None on Esc."""
    words = [w for w in levels.words if service.format != "anthropic" or w in custom.CLAUDE_EFFORTS]
    if not words:
        kept = was if levels.failed else ""
        if levels.words or levels.probed or not levels.known:
            terminal.note(t("custom.effort.kept", host=service.host, effort=kept) if kept
                          else t("custom.effort.not_found", host=service.host))
        return kept
    default = t("custom.effort.default.now", now=levels.default) if levels.default else t("custom.effort.default")
    options = [default, *words]
    i = terminal.menu(t("custom.effort.ask", model=service.model), options,
                      why=[t("custom.effort.some_missing", host=service.host)] if levels.failed else [],
                      default=options.index(was) if was in words else 0)
    return None if i is None else "" if i == 0 else options[i]


def _levels(service: custom.Service, key: str) -> custom.Levels:
    """The model's levels: from the service's list, else by asking it for each. `failed` too when the list didn't
    answer and asking found none: the list may still have them."""
    with terminal.working(t("custom.effort.looking", host=service.host)):
        levels = custom.levels(service, key)
        if levels.known:
            return levels
        asked = custom.probe(service, key)
    return replace(asked, failed=True) if levels.failed and not asked.words else asked


def _tested(service: custom.Service, key: str, was: str = "") -> tuple[custom.Service, str] | None:
    """`service` and its effort level once its tool is there, its host has the consent and the test at that level
    passed; a model that didn't read the picture only with the customer's explicit yes. A level the service refuses
    is asked again. `was`: the level saved for this same service. None when a step stopped: nothing was saved."""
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
        levels = _levels(service, key)
        if (effort := _effort(service, levels, was)) is None:
            return None
        while True:
            terminal.page([t("custom.test.running", host=service.host, tool=b.tool)], keep_notes=True)
            try:
                tried = b.try_out(effort)
            except config.ConfigError as e:
                tried = custom.Tried(terminal.error_text(e))
            if not tried.why:
                break
            terminal.note(tried.why, err=True)
            if tried.rejected:
                # another level only when some were found: a kept one can be refused while the service lists none
                options = [*(["other"] if levels.words else []), "use_default", "cancel"]
                i = terminal.menu(t("custom.effort.rejected", effort=effort, model=service.model),
                                  [t(f"custom.effort.{o}") for o in options])
                picked = "cancel" if i is None else options[i]
                if picked == "cancel" or picked == "other" and (effort := _effort(service, levels, "")) is None:
                    return None
                if picked == "use_default":
                    effort = ""
                continue
            if terminal.menu(t("custom.test.failed"), [t("setup.ai.retry"), t("custom.test.stop")]) != 0:
                return None
            if levels.failed:  # the service may answer now: its levels again too
                levels = _levels(service, key)
                if (effort := _effort(service, levels, effort)) is None:
                    return None
        if levels.probed and (effort in levels.words or not effort):  # the service reported it back when asked
            said = effort or levels.default
        elif not levels.known:  # its answers name no level; none came: what it reported before for the kept level
            said = service.reported if levels.failed and effort == was else ""
        else:
            with terminal.working(t("custom.effort.reading", host=service.host)):
                said = custom.reported(service, key, effort)
            if not said and not effort:
                said = levels.default  # as its list says
        service = replace(service, reported=said)
    if tried.images:
        return replace(service, images=True), effort
    yes = terminal.confirm(t("custom.images.ask", model=service.model), default=None, yes=t("custom.images.yes"),
                           warn=[t("custom.images.warn.checks"), t("custom.images.warn.quality")])
    return (replace(service, images=False), effort) if yes else None


def run() -> bool:
    """The whole flow; True when a tested service was saved. Esc or a failed step changes nothing."""
    terminal.require_terminal("config custom_url")
    config.refuse_if_running("custom_url")
    old = custom.saved()
    if (answered := _asked(old)) is None:
        return False
    service, key = answered
    # the saved level is offered first for the same service only: another address, format or model asks afresh
    was = ""
    if (old.url, old.format, old.model) == (service.url, service.format, service.model):
        service, was = replace(service, reported=old.reported), custom.saved_effort()
    # "keep the saved key": read now, and only when it is still the one entered for this host
    return _save(_tested(service, custom.stored_key(service.host) if key is None else key, was), key, "custom_url")


def run_effort() -> bool:
    """`harmonify config custom_effort`: the saved service's effort level asked again and tested, its other answers
    kept. True when a tested level was saved; Esc, a refusal or a failed test keeps the saved one."""
    terminal.require_terminal("config custom_effort")
    config.refuse_if_running("custom_effort")
    old = custom.saved()
    if not old.ready:
        raise config.ConfigError.keyed("custom.effort.no_service")
    tested = _tested(old, custom.stored_key(old.host) if old.key else "", custom.saved_effort())
    return _save(tested, None, "custom_effort")


def _save(tested: tuple[custom.Service, str] | None, key: str | None, command: str) -> bool:
    if tested is None:
        terminal.note(t("custom.unchanged"), err=True)
        return False
    from harmonify.migration import index
    from harmonify.system import secret_store

    service, effort = tested
    try:
        # a migration that started while the questions were open reads the one stored key: never replaced under it
        with index.shared(f"config {command}"):
            custom.save(service, key, effort)
    except secret_store.SecretStoreError as e:  # the password store refused (a cancelled Keychain prompt)
        terminal.note(str(e), err=True)
        terminal.note(t("custom.unchanged"), err=True)
        return False
    terminal.note(t("custom.saved", model=service.model, host=service.host,
                    effort=custom.effort_words(effort, service.reported)))
    return True
