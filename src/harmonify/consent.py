"""Consent and acknowledgement before anything is sent to an AI provider: two texts per provider, each answered yes or
no with no default and no timeout, kept per provider and text version in `<settings folder>/consent.json`. A "no"
records nothing, so the next migration asks again; a change to what is sent or what the AI can do raises that text's
version in VERSIONS, so everyone is asked again. The short points are part of their text's version. The
acknowledgement names how the AI tool is signed in, so it is kept with that login kind and asked again when it
changes."""

from __future__ import annotations

import contextlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from harmonify import config, terminal
from harmonify.messages import t
from harmonify.system import files

if TYPE_CHECKING:
    from harmonify.ai import backend

Which = Literal["consent", "ack"]
FILE = "consent.json"
FORMAT = 1
# provider -> (consent text version, acknowledgement text version); raised by the change that alters what a text says.
# The consents' line about the interactive fix mode (what is typed there also goes to the provider) came without a
# raise on purpose: who accepted before isn't asked again for it
VERSIONS: dict[str, tuple[int, int]] = {"anthropic": (4, 6), "openai": (5, 7)}
# the customer's own AI service (harmonify.ai.custom): kept per host, as "custom:<host>", every host on these texts
CUSTOM = "custom:"
CUSTOM_VERSIONS = (1, 1)
AI = {"anthropic": "claude", "openai": "gpt"}  # the AI whose backend names the provider (Backend.provider)
LINKS = {  # checked against the providers' privacy pages (OpenAI's refuse automated reads)
    "anthropic": ("https://claude.ai/new#settings/data-privacy-controls", "https://www.anthropic.com/legal/privacy"),
    "openai": ("https://chatgpt.com/#settings/DataControls", "https://openai.com/policies/privacy-policy/"),
}


def old_windows() -> str:
    """".old_windows" on a Windows without process containers, where the AI's commands keep their internet (the
    Low-integrity box, for both AIs), else "": the variant of every sandbox text that says they can't go online."""
    if sys.platform != "win32":
        return ""
    from harmonify.system.box import windows

    return ".old_windows" if windows.claude_box()[0] == windows.LOW else ""


def tip() -> list[str]:
    """The line under an .old_windows sandbox text: the Windows update that closes the commands' internet too."""
    return [t("box.old_windows.tip")] if old_windows() else []


def provider_of(ai: str) -> str:
    """The provider id of an `ai` value, from its backend."""
    from harmonify.ai import backend

    return backend.get(ai).consent_id


def _backend(provider: str) -> backend.Backend:
    """The backend of the AI whose consent is kept under `provider`: a custom service's is kept per host."""
    from harmonify.ai import backend

    if not provider.startswith(CUSTOM):
        return backend.get(AI[provider])
    if (b := backend.get("custom")).consent_id != provider:  # never one host's text shown for another's record
        raise config.ConfigError.keyed("ai.custom.other_host", host=provider.removeprefix(CUSTOM))
    return b


def _texts(provider: str) -> tuple[int, int]:
    """`provider`'s text versions: VERSIONS', or the custom texts' for a custom service's host."""
    return CUSTOM_VERSIONS if provider.startswith(CUSTOM) else VERSIONS[provider]


def _file() -> Path:
    return config.config_path() / FILE


def _read() -> dict:
    """The record; {} when missing, unreadable or malformed: then nothing counts as given (asked again, never
    assumed)."""
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    providers = data.get("providers") if isinstance(data, dict) else None
    return providers if isinstance(providers, dict) else {}


def _versions(provider: str) -> dict:
    v = _read().get(provider)
    return v if isinstance(v, dict) else {}


def _kind(provider: str) -> str:
    """The live login kind of the provider's AI tool, worked out once per command; a refusal or "can't
    check" raises its keyed ConfigError."""
    return _backend(provider).live().how


def _skills(provider: str) -> str:
    """The `<ai>_own_skills` setting of the provider's AI ("on" or "off"), which the consent names when on."""
    if provider.startswith(CUSTOM):  # its tool runs on harmonify's own folder: none of the customer's skills
        return "off"
    return "on" if _backend(provider).own_skills() else "off"


def given(provider: str, which: Which | None = None) -> bool:
    """Both texts (or `which`) recorded at their current versions; the consent also for today's skills setting, the
    acknowledgement for today's live login kind, which each names. The consent alone never runs the login
    detection."""
    rec, current = _versions(provider), dict(zip(("consent", "ack"), _texts(provider)))
    return all(rec.get(w) == current[w] and (rec.get("consent_skills") == _skills(provider) if w == "consent"
                                             else rec.get("ack_login") == _kind(provider))
               for w in ((which,) if which else current))


def status(provider: str) -> tuple[int, int, str] | None:
    """(consent version, acknowledgement version, when the consent was given) as recorded, whether or not they are
    current; None when either text was never agreed to."""
    rec = _versions(provider)
    c, a, when = rec.get("consent"), rec.get("ack"), rec.get("consent_when", rec.get("when"))  # when: an earlier one-date record
    if not (isinstance(c, int) and isinstance(a, int) and isinstance(when, str)):
        return None
    return c, a, when


def shown_version(s: tuple[int, int, str]) -> str:
    """The text version doctor and the report name: "1" while both texts share it, else "consent.ack" ("2.1")."""
    return str(s[0]) if s[0] == s[1] else f"{s[0]}.{s[1]}"


def record(provider: str, which: Which) -> None:
    """Records `which`'s current version for `provider` with its own time (the acknowledgement with the live login kind
    it was shown for), atomically under the settings lock: a kill leaves the old file or the new one."""
    from harmonify.agent.hmfy.locks import lock

    kind = _kind(provider) if which == "ack" else ""  # before the lock: the detection may run the tool
    config.config_dir()
    with lock(config.lock_file("config.lock"), "settings", wait=10):
        path = _file()
        for stale in path.parent.glob("consent-tmp-*.json"):  # left by a writer killed mid-write
            with contextlib.suppress(OSError):
                stale.unlink()
        providers = _read()
        rec = providers.get(provider) if isinstance(providers.get(provider), dict) else {}
        rec = rec | {which: _texts(provider)[which == "ack"],
                     f"{which}_when": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        if which == "ack":
            rec["ack_login"] = kind
        else:
            rec["consent_skills"] = _skills(provider)
        data = {"format": FORMAT, "providers": providers | {provider: rec}}
        # .json and no leading dot: the agent's Read(<cfg>/*.json) deny covers the temp file too
        files.atomic_write(path, (json.dumps(data, indent=2) + "\n").encode(), mode=0o600, prefix="consent-tmp-",
                           suffix=".json")


def text(provider: str, which: Which) -> str:
    """The text for `provider`, its title first, paragraphs apart; the acknowledgement names the live login. The
    question is `question`'s."""
    from harmonify.ai import backend

    b = _backend(provider)
    claude = b.driver == "claude"
    if which == "consent" and b.name == "custom":  # an address harmonify doesn't know: no settings or policy to name
        keys = ["consent.sent.custom", "consent.follow_up", "consent.names.custom", "consent.provider.custom", "consent.web", "consent.rules"]
        return "\n\n".join([t("consent.title", provider=b.provider), *(t(k, provider=b.provider, tool=b.tool)
                                                                       for k in keys)])
    if which == "consent":
        training, privacy = LINKS[provider]
        own = ".claude" if claude else ".gpt"
        keys = ["consent.sent", "consent.follow_up", f"consent.names{own}", "consent.provider", "consent.web",
                *(["consent.own_skills"] if b.own_skills() else []), "consent.rules"]
        params = {"provider": b.provider, "tool": b.tool, "training_url": training, "privacy_url": privacy,
                  "which": b.own_skills_words() if b.own_skills() else ""}
        return "\n\n".join([t("consent.title", provider=b.provider), *(t(k, **params) for k in keys)])
    paras = [t("ack.title"), t("ack.claude" if claude else "ack.gpt")]
    if b.name == "custom":
        paras.append(t("ack.own_tool.custom", tool=b.tool, provider=b.provider, how=b.how_words("api_key")))
    elif (login := b.live()).how:  # signed out: the AI check says so before anything is asked
        own = t("ack.own_tool", tool=b.tool, how=b.how_words(login.how, login.source, login.plan))
        own += " " + t("ack.own_tool.env", tool=b.tool) if b.login_var(login.how) else ""
        own += " " + t("ack.own_tool.subscription", tool=b.tool) if login.how not in backend.KEY_KINDS else ""
        paras.append(own)
    rights = t(("ack.rights.claude" if claude else "ack.rights.gpt") + old_windows())
    return "\n\n".join([*paras, rights, *tip(), t("ack.build_fix", provider=b.provider), t("ack.phones")])


def points(provider: str, which: Which) -> list[str]:
    """The short points setup shows above its question: a faithful summary of `text`, built from the same facts (the
    provider and tool, the acknowledgement's live login kind). Lines ending in ":" lead the items under them."""
    from harmonify.ai import backend
    from harmonify.cli.uninstall import ACCOUNTS, DOT

    b = _backend(provider)
    claude = b.driver == "claude"
    p = {"provider": b.provider, "tool": b.tool}
    own = ".custom" if b.name == "custom" else ""
    if which == "consent":
        return [t("consent.short.intro" + own, **p), t("consent.short.keeps" + own, **p)]
    lines = [t("ack.short.works.claude" if claude else "ack.short.works", **p)]
    if own:
        lines.append(t("ack.short.custom", **p))
    elif how := b.live().how:  # signed out: no login line, as in `text`
        lines.append(t("ack.short.key") if how in backend.KEY_KINDS
                     else t("ack.short.subscription", account=ACCOUNTS.get(b.name, b.provider)))
    rights = t(("ack.short.rights.claude" if claude else "ack.short.rights.gpt") + old_windows())
    return [lines[0], *(DOT + line for line in [*lines[1:], rights, *tip(), t("ack.short.phones"),
                                                  t("ack.short.rules")])]


def question(provider: str, which: Which) -> str:
    return t("consent.ask", provider=_backend(provider).provider) if which == "consent" else t("ack.ask")


def _warnings(lines: list[str]) -> list[str]:
    """`points` as a question block's `·` lines: a line ending in ":" keeps the items under it."""
    from harmonify.cli.uninstall import DOT

    out: list[str] = []
    for line in lines:
        if line.startswith(DOT) and out and out[-1].split("\n")[0].endswith(":"):
            out[-1] += "\n· " + line.removeprefix(DOT)
        else:
            out.append(line.removeprefix(DOT))
    return out


def _done(provider: str, which: Which) -> tuple[str, tuple[str, str]]:
    """The ✓ line a migrate screen for `which` shrinks to: its label, and its words for the yes and the no."""
    if which == "ack":
        return t("ack.done"), (t("ack.done.accepted"), t("term.no"))
    return t("consent.done", provider=_backend(provider).provider), (t("consent.done.given"), t("term.no"))


def confirm(provider: str, which: Which) -> bool:
    """migrate's short screen for one text: its points as warnings, the full text behind `?`; only a choice answers
    (no default, no timeout, Esc does nothing). Records nothing."""
    yes = t("consent.agree") if which == "consent" else t("ack.accept")
    done, answers = _done(provider, which)
    return terminal.confirm(question(provider, which), default=None, esc_cancels=False, yes=yes,
                            warn=_warnings(points(provider, which)), details=text(provider, which), done=done,
                            answers=answers) is True


def merged_needed(provider: str) -> bool:
    """Neither text given: migrate asks both on one screen (`ask_merged`). The login kind the acknowledgement names is
    worked out only once the consent is known to be missing. Signed out, or a login that can't be checked: False, so
    each text is asked at its own place, after doctor has said what is wrong."""
    if given(provider, "consent"):
        return False
    try:
        return bool(_kind(provider)) and not given(provider, "ack")
    except config.ConfigError:
        return False


def _first() -> bool:
    """No text agreed to before, for any provider or version, and no migration: the merged screen's "first migration"
    title. An index that can't be read counts as a migration."""
    from harmonify.migration import index

    try:
        return not _read() and not index.entries(save=False)
    except config.ConfigError:
        return False


def ask_merged(provider: str) -> bool:
    """migrate's first-run screen: what the provider receives and what the AI can do, worded for the live login kind,
    both full texts behind `?`; only a choice answers. "I agree" records both texts, each as `record` does; a no
    records nothing."""
    from harmonify.ai import backend
    from harmonify.cli.uninstall import ACCOUNTS

    b = _backend(provider)
    p = {"provider": b.provider, "tool": b.tool}
    own = ".custom" if b.name == "custom" else ""
    prefix = "consent.merged.works.gpt" if b.driver == "codex" else "consent.merged.works"
    works = t(prefix + ".key" + old_windows(), **p) if _kind(provider) in backend.KEY_KINDS else \
        t(prefix + old_windows(), account=ACCOUNTS.get(b.name, b.provider), **p)
    done, answers = _done(provider, "consent")
    if terminal.confirm(t("consent.merged.title" if _first() else "consent.merged.title.again"), default=None, esc_cancels=False, yes=t("consent.merged.agree"),
                        warn=[t("consent.merged.sent" + own, **p), works, *tip()],
                        note=t("consent.merged.keeps" + own, **p),
                        details=text(provider, "consent") + "\n\n" + text(provider, "ack"), done=done,
                        answers=answers) is not True:
        return False
    record(provider, "consent")
    record(provider, "ack")
    return True


def ask(provider: str, which: Which) -> bool:
    """migrate's form: `which` unless it is given for today's text (and login kind), recorded on yes. False on a no,
    recording nothing."""
    if given(provider, which):
        return True
    if not confirm(provider, which):
        return False
    record(provider, which)
    return True


def ask_setup(provider: str, which: Which) -> bool | None:
    """Setup's form: the points above a menu with nothing selected (no timeout in a frame), the full text behind `?` and
    the last item, the training-settings link on `O` (the consent). True on yes, False on No, None on Esc. Records
    nothing."""
    yes = t("consent.agree") if which == "consent" else t("ack.accept")
    i = terminal.menu(question(provider, which), [yes, t("term.no")], default=None, why=points(provider, which),
                      more=text(provider, which), more_item=t("consent.read_full"),
                      link=LINKS[provider][0] if which == "consent" and provider in LINKS else "")
    return None if i is None else i == 0


def save_shown(provider: str, which: Which) -> Path:
    """What setup showed for a yes, before `record` keeps it: `<settings folder>/consent/<provider>-v<n>.txt` (the
    acknowledgement `<provider>-ack-v<n>.txt`), mode 600: a head line (the provider, the language, the setting the text
    names), the points, a blank line, the full text. Returns its path."""
    from harmonify.agent.hmfy.locks import lock
    from harmonify.messages import language

    n = _texts(provider)[which == "ack"]
    stem = provider.replace(":", "-")  # custom:<host>: no colon in a Windows file name
    if which == "ack":
        name, setting = f"{stem}-ack-v{n}.txt", f"acknowledgement, login {_kind(provider)}"
    else:
        name, setting = f"{stem}-v{n}.txt", f"consent, own skills {_skills(provider)}"
    head = f"{_backend(provider).provider} {setting}, text version {n}, language {language()}"
    data = "\n".join([head, *points(provider, which), "", text(provider, which)]) + "\n"
    folder = config.private_dir(config.config_dir() / "consent", own=True)
    with lock(config.lock_file("config.lock"), "settings", wait=10):
        for stale in folder.glob("consent-tmp-*.txt"):  # left by a writer killed mid-write
            with contextlib.suppress(OSError):
                stale.unlink()
        files.atomic_write(folder / name, data.encode(), mode=0o600, prefix="consent-tmp-", suffix=".txt")
    return folder / name
