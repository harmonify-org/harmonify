"""harmonify config: show, change or reset settings. With no arguments in a terminal, one screen redrawn in place:
every setting in one list to search, an on/off or a short choice changed right there and the others on their own
screen; else one `KEY = VALUE (source)` line per setting."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from harmonify import config, consent, messages, signing, terminal
from harmonify.ai import backend
from harmonify.messages import Key, t
from harmonify.terminal import blocks
from harmonify.toolchain import huawei

TABS = ("ai", "phones", "signing", "folders", "tools", "network", "general")  # the settings' groups, in list order
IN_PLACE = 8  # the most choices the list opens under a row; more (the timeout's minutes) get their own screen
NAME = 34  # a setting's own name up to this wide stands on its row; a longer one gives way to the short one
ANDROID_ONLY = ("android_device", "android_sdk_dir")  # not shown for iOS apps only, still kept
IOS_ONLY = ("ios_device",)  # not shown for Android apps only
_lists: dict[str, tuple[list[backend.Model], str]] = {}  # each AI's model list, asked once per command
_over: dict[str, tuple[str, Path] | None] = {}  # huawei.passed_over(), which starts node: once until a change


def _label(key: str) -> str:
    return t(f"config.label.{key}")


def _word(key: str, choice: str) -> str:
    """A choice in the user's language: question_timeout's minutes as "5 min"."""
    if key == "question_timeout" and choice != "off":
        return t("config.minutes", n=choice)
    if key.endswith("_effort"):  # the AI tool's own words
        return choice
    return t(f"config.value.{choice}")


def _value(key: str, v: str) -> str:
    if key == "proxy" and v in ("", "none"):
        return t("config.value.no_proxy")
    if key == "company_certificate" and v:  # shown by name: harmonify uses its own copy
        return Path(v).name
    if key == "proxy_login":  # the proxy the saved login is for; the login itself is never shown ("set" follows)
        return f"***@{v}" if v else t("config.login.none")
    if key == "custom_key":  # the host the saved key is for; the key itself is never shown
        return t("custom.key.for", host=v) if v else t("custom.key.none")
    if key == "custom_format" and v:
        return t(f"config.value.{v}")
    if key == "custom_effort":
        from harmonify.ai import custom

        s = custom.saved()
        return custom.effort_words(v, s.reported) if s.ready else t("config.not_found")
    if key == "project_signing" and not v:  # no default: setup asks (step 17)
        return t("config.value.project_signing_unset")
    return v or t("config.not_found")


def _phones() -> list[tuple[str, str]]:
    """The confirmed migration phones as (serial, shown line), HarmonyOS ones first."""
    return [(s, t("config.migration_phones.line", kind=Key(f"device.kind.{kind}"), serial=s))
            for kind, serials in config.phones().items() for s in serials]


def _signing_files() -> str:
    """The signing files line: the certificate, the key store and its key, and when the first of them ends."""
    data = signing.state()
    if data is None or (key := signing.key_facts(data.get("key"))) is None:
        return t("signing.none")
    return t("signing.files_line_auto" if key.auto else "signing.files_line", cert=key.cert_name,
             keystore=key.keystore_name, alias=key.alias, date=signing.day(key.cert_not_after))


def _default_profile() -> str:
    """The default profile line, in "one profile for all apps" mode; "" otherwise."""
    if signing.mode() != "shared" or (p := signing.saved_profile((signing.state() or {}).get("profile"))) is None:
        return ""
    return t("signing.profile_line", bundle=p.bundle, date=signing.day(p.not_after), n=len({u.lower() for u in p.udids}))  # a phone listed in both cases is one phone


def _sourced(text: str, source: str) -> str:
    """`text (source words)`; `text` alone for a value not found (source "")."""
    return f"{text} ({t(f'config.source.{source}')})" if source else text


def _passed_over(key: str) -> tuple[str, str] | None:
    """The tools folder in use and the line saying why the saved one isn't; None for any other case."""
    if key != "harmonyos_tools_dir":
        return None
    if key not in _over:
        _over[key] = huawei.passed_over()
    if (over := _over[key]) is None:
        return None
    return str(over[1]), over[0]


def _warned(key: str) -> list[str]:
    """The warning line under the tools folder in use, why the saved one isn't; none for any other case."""
    return [terminal.WARNING + over[1]] if (over := _passed_over(key)) else []


def _get(key: str) -> tuple[str, str]:
    """config.get, the source "" for a value not found: never "not found (found on this computer)"; the tools folder
    in use, not a saved one that was passed over; "" too for an effort level whose text says "default" itself."""
    if over := _passed_over(key):
        return over[0], "found"
    v, source = config.get(key)
    if key == "custom_effort" and not v and _value(key, v) != t("config.not_found"):
        return v, ""
    return v, "" if not v and source == "found" else source


def _line(key: str) -> str:
    if config.SETTINGS[key].listed:  # one phone per line under the key
        if not (phones := _phones()):
            return f"{key} = {t('config.migration_phones.none')} ({t('config.source.default')})"
        return "\n".join([f"{key} ({t('config.source.set')}):", *(f"  {line}" for _, line in phones)])
    if key == "signing_files":
        return f"{key} = {_signing_files()}"
    v, source = _get(key)
    line = f"{key} = {_sourced(_value(key, v), source)}"
    if over := _passed_over(key):
        return "\n".join([line, *blocks.marked("!", over[1])])
    return line + f"\n  {profile}" if key == "profile_mode" and (profile := _default_profile()) else line


def _note(key: str) -> None:
    if key == "migrations_dir":
        terminal.note(t("config.new_only"))


def _tools_dir(value: str) -> bool | None:
    """Changes the tool folder to `value` ("" = the default), offering to move what is in the old one (default Yes;
    Esc changes nothing: None). Whether the old folder was left holding something."""
    from harmonify import cache, toolchain
    from harmonify.migration import index

    config.refuse_if_running("tools_dir")
    old, new = toolchain.tools_path(), Path(value) if value else config.default_tools_dir()
    names = cache.own(old) if os.path.realpath(old) != os.path.realpath(new) else []
    if names and terminal.is_interactive():
        size = toolchain.size(sum(cache.usage(old / n)[0] for n in names))
        answer = terminal.confirm(t("cache.move_ask", size=size, folder=new), default=True)
        if answer is None:
            return None
        if answer:
            with index.shared("config tools_dir"):
                failed = cache.move(old, new, value)
            for path, why in failed:
                terminal.note(t("cache.failed", path=path, error=why), err=True)
            return False
    cache.leave(old if names else None, value)
    return bool(names)


def _gate(b: backend.Backend) -> None:
    """GPT's checks before it is chosen: the company layers' refusals and the doctor read a round needs; the settings
    that only loosen harmonify's limits are warned, never refused. Not installed yet: doctor says so."""
    if b.driver == "codex" and b.program() is not None and (lim := b.checks(None)).loosened:  # type: ignore[attr-defined]
        terminal.note(t("ai.codex_loosened", what="; ".join(lim.loosened)))


def _no_fast() -> bool:
    """This Codex answered that it doesn't run its fast tier: gpt_fast is off (fast_probe), and its row can't be
    changed. Codex can't be asked: False here, and turning it on says why (_set)."""
    from harmonify.ai import codex

    return codex.fast_probe() is False


def _set(key: str, raw: str) -> None:
    _over.clear()
    left = False
    if key == "ai":
        b = backend.get(config.SETTINGS[key].check(raw))
        if b.name == "custom" and not b.live().ok:  # never the AI before its questions and test passed
            raise config.ConfigError.keyed("ai.custom.unset")
        _gate(b)
    if key == "gpt_fast" and config.SETTINGS[key].check(raw) == "on":
        from harmonify.ai import codex

        if not codex.fast_support():  # a Codex that can't be asked: its own reason
            raise config.ConfigError.keyed("config.fast.unsupported")
        config.decline_fast(False)  # asked again only if turned off later
    if key == "ios_device":  # the iPhone through its flow (harmonify's app on it), the Simulator removing that app
        if config.SETTINGS[key].check(raw) == "iphone":
            raise config.ConfigError.keyed("config.ios_device.iphone")
        from harmonify.setup import devices

        devices.to_simulator()
    elif key == "tools_dir":
        if (left := _tools_dir(config.SETTINGS[key].check(raw))) is None:
            return
    else:
        config.set_value(key, raw)
    terminal.note(t("config.saved", label=_label(key), value=_shown(key)[0]))
    _note(key)
    if left:
        terminal.note(t("config.tools_dir_new_only"))


def _remove(serial: str) -> None:
    if not config.remove_phone(serial):
        raise config.ConfigError.keyed("config.migration_phones.not_there", serial=serial)
    terminal.note(t("config.migration_phones.removed", serial=serial))


def _reset(key: str) -> None:
    _over.clear()
    if key == "tools_dir":
        if (left := _tools_dir("")) is not None:
            _reset_done(key)
            if left:
                terminal.note(t("config.tools_dir_new_only"))
        return
    if (own := config.SETTINGS[key].reset) is not None:
        config.refuse_if_running(key)
        own()
    else:
        config.reset(key)
    _reset_done(key)


def _flow(key: str) -> None:
    config.refuse_if_running(key)
    flow = config.SETTINGS[key].flow
    assert flow is not None
    flow()


def _reset_done(key: str) -> None:
    shown, source = _shown(key)
    terminal.note(t("config.reset_done", label=_label(key), value=shown, source=t(f"config.source.{source}"))
                  if source else t("config.reset_done_plain", label=_label(key), value=shown))
    _note(key)


def _shown(key: str) -> tuple[str, str]:
    """The shown value of `key` and its source ("" for a value not found)."""
    if config.SETTINGS[key].listed:
        phones = _phones()
        source = "set" if phones else "default"
        shown = ", ".join(line for _, line in phones) or t("config.migration_phones.none")
    else:
        v, source = _get(key)
        shown = _word(key, v) if v in config.SETTINGS[key].choices else _value(key, v)
    return shown, source


def _models(ai: str) -> tuple[list[backend.Model], str]:
    """The AI's model list and what to say when it isn't fresh, asked once per command (Codex may take a moment)."""
    if ai not in _lists:
        b = backend.get(ai)
        terminal.page([t("config.models.getting", tool=b.tool)], keep_notes=True)
        _lists[ai] = b.models()
    return _lists[ai]


def _model(ai: str) -> backend.Model | None:
    """The saved model of `ai` as its list has it; None when the list doesn't."""
    name = config.get(f"{ai}_model")[0]
    return next((m for m in _models(ai)[0] if m.name == name), None)


def _pick_model(ai: str) -> None:
    """A list to pick from, never a typed name (`config <ai>_model NAME` still takes any). A saved model the list
    doesn't hold stays, marked; an effort the picked model doesn't take is lowered, and the result line says so."""
    b, key = backend.get(ai), f"{ai}_model"
    models, said = _models(ai)
    current = config.get(key)[0]
    names = [m.name for m in models] + ([] if any(m.name == current for m in models) else [current])
    w = max(map(terminal._width, names))
    options = [f"{terminal.pad(m.name, w)}  {t('config.models.default')}" if m.default else m.name for m in models]
    if len(names) > len(models):
        options.append(f"{terminal.pad(current, w)}  {t('config.models.not_listed')}")
    i = terminal.menu(terminal.paint(t("config.models.ask"), "bold"), options, default=names.index(current),
                      below=[said] if said else [])
    if i is None or i >= len(models) or models[i].name == current:
        return
    _set(key, models[i].name)
    effort_key = f"{ai}_effort"
    if (effort := config.get(effort_key)[0]) != (fit := b.fit_effort(models[i], effort)):
        config.set_value(effort_key, fit)
        terminal.note(t("config.effort_lowered", model=models[i].name, old=effort, new=fit))
    if note := b.model_note(models[i].name):
        terminal.note(t(note))


def _state(b: backend.Backend) -> str:
    """ready, missing (not installed), signed_out or unknown: the tool's own checks, no network."""
    if b.name == "custom" and not b.service.ready:  # type: ignore[attr-defined]
        return "unset"
    if b.program() is None:
        return "missing"
    try:
        return "ready" if b.live().ok else "signed_out"
    except config.ConfigError:
        return "unknown"


def _get_ready(b: backend.Backend) -> bool:
    """Setup's own steps for a tool that isn't ready: install it, sign in, the consent when it isn't given. False
    when one stopped (Esc, a failed step): then nothing changed. Ctrl+C goes up, changing nothing either."""
    from harmonify.setup import ai as setup_ai

    if b.name == "custom":  # its own questions, consent and test: saved only once they passed
        from harmonify.cli import custom_flow

        return custom_flow.run()
    login, ready = f"{b.name}_login", False
    old = config.value(login)  # the sign-in step may save the both-logins choice before a later step stops
    try:
        if b.program() is None and not setup_ai._install(b):
            return False
        if setup_ai._sign_in(b) != "done":
            return False
        provider = b.consent_id
        if not consent.given(provider, "consent"):
            if not consent.ask_setup(provider, "consent"):
                return False
            path = consent.save_shown(provider, "consent")  # before the record, as setup: a recorded yes has its text
            consent.record(provider, "consent")
            terminal.note(t("setup.consent.saved", path=terminal.short_path(path)))
        ready = True
        return True
    finally:
        _lists.pop(b.name, None)  # installed or signed in now: its list is asked again, and Codex's fast tier
        from harmonify.ai import codex

        codex.fast_probe.cache_clear()
        if not ready and config.value(login) != old:
            config.update(lambda data: data.update({login: old}) if old else data.pop(login, None))


def _pick_ai() -> None:
    """The AI tools with their state; a tool that isn't ready gets its setup steps here first, then the switch."""
    names = backend.AVAILABLE
    states = [_state(backend.get(n)) for n in names]
    labels = [t(f"config.value.{n}") for n in names]
    w = max(map(terminal._width, labels))
    current = config.get("ai")[0]
    i = terminal.menu(terminal.paint(t("config.ai.ask"), "bold"), [f"{terminal.pad(label, w)}  {t(f'config.ai.state.{s}')}"
                                           for label, s in zip(labels, states)],
                      default=names.index(current) if current in names else 0, below=[t("config.ai.below")])
    if i is None or names[i] == current and states[i] == "ready":
        return
    b = backend.get(names[i])
    if states[i] == "ready":
        _gate(b)
    elif not _get_ready(b):  # its sign-in step ran the same checks as _gate
        terminal.note(t("config.ai.unchanged", value=_shown("ai")[0]))
        return
    config.set_value("ai", b.name)
    terminal.note(t("config.saved", label=_label("ai"), value=labels[i]))


def _choices(key: str) -> tuple[str, ...]:
    """The choices offered for `key`: an effort only the saved model's (all of the tool's when the list hasn't it)."""
    if key.endswith("_effort"):
        ai = key.removesuffix("_effort")
        return m.efforts if (m := _model(ai)) is not None else backend.get(ai).efforts
    return config.SETTINGS[key].choices


def _edit(key: str) -> None:
    s = config.SETTINGS[key]
    if s.flow is not None:
        _flow(key)
        return
    if key == "ai":
        _pick_ai()
        return
    if key.endswith("_model"):
        _pick_model(key.removesuffix("_model"))
        return
    if key == "gpt_fast" and _no_fast():
        raise config.ConfigError.keyed("config.fast.unsupported")
    shown, source = _shown(key)
    question = terminal.paint(t(f"config.ask.{_short(key)}"), "bold")
    now = f"  {t('config.now')}"
    letter = hint = ""
    over = _passed_over(key)
    if source == "set" or over:  # R only where it changes something
        default = _default(key)
        letter, hint = "r", t("config.hint.reset", value=default) if default else t("config.hint.reset_found")
    if s.listed:  # a phone removes it; R removes them all
        phones = _phones()
        options = [line for _, line in phones] or [_capital(t("config.migration_phones.none")) + now]
        i = terminal.menu(question, options, below=[_about(key)], letter=letter, hint=hint)
        if i is not None and i < len(phones):
            _remove(phones[i][0])
        elif i == len(options):
            _reset(key)
        return
    v = config.get(key)[0]
    if choices := _choices(key):  # the choices themselves, the highlighted one explained
        options = [_capital(_word(key, c)) + (now if c == v else "") for c in choices]
        i = terminal.menu(question, options, default=choices.index(v) if v in choices else 0, letter=letter, hint=hint,
                          about=[t(f"signing.mode_{c}") if key == "profile_mode" else _about(key) for c in choices])
        if i == len(choices):
            _reset(key)
        elif i is not None and choices[i] != v:  # "✓ now" changes nothing
            _set(key, choices[i])
        return
    shown = (terminal.short_path(shown) if s.path else shown) if v not in ("", "none") else _capital(shown)
    if s.path:  # its end in view, as on the list
        shown = terminal.middle(shown, terminal._screen()[0] - terminal._width(f"> 1. {now}"))
    i = terminal.menu(question, [shown + now, t("config.menu.type_path" if s.path else "config.menu.type_value")],
                      below=[*_warned(key), _about(key)], letter=letter, hint=hint)
    if i == 2:
        _reset(key)
    elif i == 1:
        ask = "config.ask_path" if s.path else "config.ask_value"
        raw = terminal.text(t(ask, label=_label(key)), esc_cancels=True)
        if raw and (s.path or key == "company_certificate"):  # a typed or dropped path, decoded once; the
            # certificate is a file too, shown by its name only (not path=True)
            raw = terminal.answer_path(raw)
        if raw and config.SETTINGS[key].check(raw) != v:  # Esc, an empty answer or the same value: no change
            _set(key, raw)


def _capital(word: str) -> str:
    return word[:1].upper() + word[1:]


def _default(key: str) -> str:
    """What R brings back, as the screen shows it; "" when harmonify looks for it (a finder may read the set value
    first, so what it gives now isn't what R brings back)."""
    if config.SETTINGS[key].listed:
        return t("config.migration_phones.none")
    v, source = config.SETTINGS[key].find()
    if source != "default":
        return ""
    if v in config.SETTINGS[key].choices:
        return _word(key, v)
    if not v:  # nothing (a company certificate): never "not found"
        return t("config.none")
    return terminal.short_path(v) if config.SETTINGS[key].path and v else _value(key, v)


def _keys(tab: str) -> list[str]:
    """The tab's settings; AI: only the chosen AI's (an unknown AI in config.json: only its row, to change it)."""
    if tab == "ai":
        if (ai := config.get("ai")[0]) not in backend.AVAILABLE:
            return ["ai"]
        if ai == "custom":
            return ["ai", *(f"custom_{k}" for k in ("url", "format", "model", "effort", "key"))]
        return ["ai", *(f"{ai}_{k}" for k in ("model", "effort", "login", "own_skills") + (("fast",) if ai == "gpt" else ()))]
    apps = config.source_apps()
    hidden = ANDROID_ONLY if apps == "ios" else IOS_ONLY if apps == "android" else ()
    return [key for key, s in config.SETTINGS.items() if s.group == tab and key not in hidden]


def _row_label(key: str) -> str:
    """A tab row's short label where the setting has one (the AI tab's: the tab already says which AI)."""
    per_ai = config.SETTINGS[key].group == "ai" and key != "ai" and not key.endswith("_effort")
    row = f"config.row.{key.split('_', 1)[1] if per_ai else key}"
    return t(row) if messages.has(row) else _label(key)


def _short(key: str) -> str:
    """The key its texts go by: an AI's own settings share theirs (gpt_effort and claude_effort: effort)."""
    return key if config.SETTINGS[key].group != "ai" or key == "ai" else key.split("_", 1)[1]


def _about(key: str) -> str:
    own = f"config.about.{key}"  # a setting with its own text (custom_effort), not its group's
    return t(own) if messages.has(own) else t(f"config.about.{_short(key)}")


def _name(key: str) -> str:
    """A setting's name on the list, which has no group titles: its own name where that is short, else its short
    label, an AI's own with the AI's name before it ("GPT sign-in")."""
    if terminal._width(full := _label(key)) <= NAME:
        return full
    short = _row_label(key)
    if config.SETTINGS[key].group != "ai" or key == "ai":
        return short
    ai = t(f"config.value.{key.split('_', 1)[0]}").split(" (")[0].split("（")[0]
    return f"{ai} {short[:1].lower() + short[1:] if short.isascii() else short}"


def _choosable(key: str) -> tuple[list[str], int, bool]:
    """The choices the list offers under `key`'s row, the saved one's place and whether Enter takes the other of two
    at once (on and off); none for a setting with its own screen: a flow, the AI and its models, an effort (its
    choices come with the model's list), the signing profiles (each choice has its own explanation there), the
    phones, a typed value, more than IN_PLACE choices."""
    s = config.SETTINGS[key]
    if s.flow is not None or s.listed or key in ("ai", "profile_mode") or key.endswith(("_model", "_effort")) or \
            (key == "gpt_fast" and _no_fast()) or not 0 < len(s.choices) <= IN_PLACE:
        return [], 0, False
    v, source = config.get(key)
    words = [_capital(_word(key, c)) for c in s.choices]
    # an on/off flips at once, and flipped back to the value harmonify takes itself it is no longer "changed"
    # (_menu); one harmonify has no value of its own for (signing in the project, until it is asked) opens its
    # choices, the way back to "not asked" among them
    # only where that value is a fixed default: one harmonify detects (China's servers) may change with the
    # computer, so its choices open and the answer is saved as given
    own, found = s.find()
    flips = set(s.choices) == {"on", "off"} and v in s.choices and own in s.choices and found == "default"
    if source == "set" and not flips:  # back to what harmonify takes itself, as R on the setting's own screen
        default = _default(key)
        words.append(t("config.back.default", value=default) if default else t("config.back.found"))
    return words, s.choices.index(v) if v in s.choices else -1, flips


def _row(key: str) -> terminal.Setting:
    words, now, flips = _choosable(key)
    if key == "signing_files":
        return _name(key), [_signing_files()], "", _about(key), False, [], 0, False
    shown, source = _shown(key)
    listed = config.SETTINGS[key].listed
    values = [line for _, line in _phones()] if listed else [shown, *_warned(key)]
    if key == "gpt_fast" and _no_fast():  # Codex asked first: its answer may turn a saved on off; the value says why
        values = [f"{shown} {t('config.fast.unsupported_mark')}"]
    mark = t("config.changed") if source == "set" and not listed else ""
    return _name(key), values or [shown], mark, _about(key), config.SETTINGS[key].path, words, now, flips


def _beside(keys: list[str], key: str) -> terminal.Steps:
    """A setting's own screen: its questions beside the list it was opened from, that row marked. The values as
    saved: nothing is asked of Codex for them (a typed `config KEY` must change nothing by itself)."""
    def value(k: str) -> str:
        if k == "signing_files":
            return _signing_files()
        return (next((line for _, line in _phones()), "") if config.SETTINGS[k].listed else "") or _shown(k)[0]

    rows = [("now" if k == key else "other", _name(k), "" if k == key else value(k)) for k in keys]
    return terminal.Steps(page=t("config.page"), place="", title=t("config.page"), now=_name(key), done="", left="",
                          rows=rows)  # type: ignore[arg-type]


def _menu() -> int:
    """The settings screen: every setting in one list. Enter changes an on/off or a short choice right there and
    opens any other setting's own screen; Esc there comes back to the same row. What a change said shows under the
    list, which is drawn again in place, never below itself. Closed, it is cleared."""
    sel, search, key = 0, "", ""
    _lists.clear()
    with terminal.framed("", ""):  # keeps what a change said for the next draw
        try:
            while True:
                _over.clear()  # each draw sees the tools as they are now (setup may have run meanwhile)
                keys = [k for tab in TABS for k in _keys(tab)]  # read once a draw: Enter opens the row drawn
                # back on the setting it left, wherever that is now (Your apps changed meanwhile: rows came or went)
                sel = keys.index(key) if key in keys else min(sel, len(keys) - 1)
                words = {w: t(f"config.list.{w}") for w in ("search", "type", "none", "move", "change", "select",
                                                              "close", "clear")}
                picked = terminal.settings(t("config.page"), lambda: [_row(k) for k in keys], sel=sel, search=search,
                                           words=words | {"back": t("config.esc.back")},
                                           count=lambda n, total: t("config.list.count", n=n, total=total),
                                           more=lambda n: t("config.list.more", n=n))
                if picked is None:
                    return 0
                sel, pick, search = picked
                key = keys[sel]
                try:
                    if pick is None:
                        _over.clear()  # the tools as they are now, not as the list found them
                        crumb = terminal.paint(f"› {_name(key)}", "grey")
                        with terminal.framed(f"{terminal.paint(t('config.title'), 'bold')} {crumb}",
                                             t("config.esc.back"), grey=True, steps=_beside(keys, key)):
                            _edit(key)
                    elif pick == len(choices := config.SETTINGS[key].choices) or \
                            (_choosable(key)[2] and choices[pick] == config.SETTINGS[key].find()[0]):
                        _reset(key)  # the way back, or an on/off flipped back to harmonify's own value
                    elif choices[pick] != config.get(key)[0]:
                        _set(key, choices[pick])
                except config.ConfigError as e:  # a refused value: say why on the screen
                    terminal.note(f"harmonify: {terminal.error_text(e)}", err=True)
        finally:
            terminal._write(terminal.CLEAR)  # no screen left behind; notes still kept print below


def help_text() -> str:
    """`harmonify help config`: its forms, then every setting on this computer in the settings list's order, with no
    group titles as on the list, with what it takes and what it is, so no one has to remember the keys."""
    pad = max(map(len, config.SETTINGS)) + 3
    lines = [t("help.config.details"), t("help.config.example"), ""]
    for key in [key for tab in TABS for key, s in config.SETTINGS.items() if s.group == tab]:
        takes = t(f"config.takes.{key}") if messages.has(f"config.takes.{key}") else ", ".join(config.SETTINGS[key].choices)
        about = f"help.config.about.{key}"
        lines += [f"  {key.ljust(pad)}{takes}", f"    {t(about) if messages.has(about) else _about(key)}"]
    return "\n".join(lines)


def _usage() -> int:
    print(t("help.config.details"), file=sys.stderr)
    return 2


def _known(key: str) -> bool:
    if key not in config.SETTINGS:
        print(t("config.unknown_key", key=key, keys=", ".join(config.SETTINGS)), file=sys.stderr)
    return key in config.SETTINGS


def run(args: list[str]) -> int:
    _over.clear()
    at = args[:1] == ["reset"]  # the key's place: a setting's earlier name still works
    args = [*args[:at], *(config.OLD_KEYS.get(a, a) for a in args[at:at + 1]), *args[at + 1:]]
    if not args:
        if terminal.is_interactive():
            return _menu()
        print("\n".join(_line(key) for key in config.SETTINGS))
        return 0
    if args[0] == "reset":
        if len(args) != 2:
            return _usage()
        if not _known(args[1]):
            return 2
        _reset(args[1])
        return 0
    key, rest = args[0], args[1:]
    if not _known(key):
        return 2
    if not rest:
        if config.SETTINGS[key].flow is not None and terminal.is_interactive():
            crumb = terminal.paint(f"› {_name(key)}", "grey")
            with terminal.framed(f"{terminal.paint(t('config.title'), 'bold')} {crumb}", t("term.esc"), grey=True,
                                 steps=_beside([k for tab in TABS for k in _keys(tab)], key)):
                _flow(key)  # its screens as the settings screen draws them
            return 0
        print(_line(key))
        _note(key)
    elif config.SETTINGS[key].listed and len(rest) == 2 and rest[0] == "remove":
        _remove(rest[1])
    elif len(rest) == 1:
        _set(key, rest[0])
    elif config.SETTINGS[key].path and (joined := terminal.joined_path(rest)):
        print(t("term.split_path", path=joined), file=sys.stderr)
        return 2
    else:
        return _usage()
    return 0
