"""The texts the harmonify commands print, by key, in English or Chinese. Never used for what the agent sees (hmfy
output, relay replies, GOAL.md): those stay English, and shared code that raises keeps its English text in `.code`
(config.ConfigError.keyed)."""

from __future__ import annotations

import functools
import re
import textwrap
from typing import Literal

from harmonify.messages import en, zh

TEXTS = {"en": en.TEXT, "zh": zh.TEXT}
TRADITIONAL = {"TW", "HK", "MO", "HANT"}  # Traditional Chinese gets English until it has its own texts

# bidi, invisible format and tag characters: text holding them shows other than it copies (Trojan Source). Not the
# zero-width (non-)joiners U+200C/U+200D: Persian, Indic and emoji text needs them, and they can't reorder a line
FORMAT = "\u061c\u200b\u200e\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f"
UNPRINTABLE = re.compile(f"[\\x00-\\x1f\\x7f-\\x9f{FORMAT}]")
ESCAPED = re.compile(r"\\(?:x[0-9a-f]{2}|u[0-9a-f]{4}|U[0-9a-f]{8})")  # one character as printable writes it


def printable(text: str) -> str:
    """Text from the project, the APK or the AI with its control and bidi/format characters escaped (an applicationId
    can't drive the terminal: ESC, OSC; an AI's line can't show other than it copies) and lone surrogates too (a folder
    name that isn't UTF-8): no encoder can print them."""
    text = UNPRINTABLE.sub(lambda m: f"\\x{ord(m[0]):02x}" if ord(m[0]) < 0x100 else f"\\u{ord(m[0]):04x}"
                           if ord(m[0]) < 0x10000 else f"\\U{ord(m[0]):08x}", text)
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


class Key(str):
    """A param that is itself a message key: rendered in the same language as the text holding it."""


class Own(str):
    """harmonify's own text, shown as it is, line breaks and all: what render gives (its values are escaped already),
    or lines harmonify joined from such texts. Any other str is escaped where a text shows it."""


# shown as they are: harmonify's own text, or a value whose text is a number or a repr, which escapes already
_AS_IS = (Own, int, float, list, tuple, set, frozenset, dict, type(None))


def shortened(text: str, limit: int) -> str:
    """`text` in at most `limit` characters, ended with "…" when cut: at a word, or at a character when no space
    comes early enough (Chinese, a long path), where cutting at a word would leave nothing."""
    cut = textwrap.shorten(text, limit, placeholder="…")
    return cut if cut != "…" else text[:limit - 1] + "…"


@functools.cache
def _shown_as_repr(lang: str, key: str) -> frozenset[str]:
    return frozenset(re.findall(r"\{(\w+)!r", TEXTS[lang][key]))


def render(lang: str, key: str, /, **params: object) -> Own:
    """`key` in `lang`. Every value is escaped (printable), whatever its type, so a name from the project, the APK or
    a file can't drive the terminal; a value the text shows with !r is left to its repr. Own and Key values are
    harmonify's own text."""
    texts, as_repr = TEXTS[lang], _shown_as_repr(lang, key)

    def shown(k: str, v: object) -> object:
        if isinstance(v, Key):
            return texts[v]
        return v if k in as_repr or isinstance(v, _AS_IS) else printable(str(v))

    return Own(texts[key].format(**{k: shown(k, v) for k, v in params.items()}))


def english(key: str, /, **params: object) -> str:
    """`key` in English with its values as they are: a ConfigError's .code, the text the agent reads."""
    texts = TEXTS["en"]
    return texts[key].format(**{k: texts[v] if isinstance(v, Key) else v for k, v in params.items()})


def t(key: str, /, **params: object) -> str:
    """`key` in the user's language."""
    return render(language(), key, **params)


def rounded_duration(seconds: float, lang: str | None = None) -> str:
    """A duration to the nearest minute, in the requested or current language."""
    lang = lang or language()
    h, m = divmod(round(seconds / 60), 60)
    if h:
        return render(lang, "time.hours", h=h, m=m) if m else render(lang, "time.h", h=h)
    return render(lang, "time.min", n=m) if m else render(lang, "time.under_min")


def has(key: str) -> bool:
    return key in en.TEXT  # the catalogue check keeps zh's keys the same


def _from_locale(name: str) -> Literal["en", "zh"]:
    parts = name.split(".")[0].split("@")[0].replace("-", "_").split("_")  # zh_Hant_TW.UTF-8, zh-Hant
    if parts[0].lower() != "zh":
        return "en"
    tags = {p.upper() for p in parts[1:]}
    if tags & {"HANS", "HANT"}:  # a script says it, whatever the region (macOS: zh-Hans-HK is Simplified)
        return "en" if "HANT" in tags else "zh"
    return "en" if TRADITIONAL & tags else "zh"


@functools.cache
def language() -> Literal["en", "zh"]:
    """`language` from config.json, else the computer's language. Never fails: a broken config.json or folder falls
    back to the computer's language, so help still works. Cached; `language.cache_clear()` after a change."""
    from harmonify import config  # config imports this module

    try:
        v = config.value("language")
    except (config.ConfigError, OSError, RuntimeError):  # RuntimeError: no HOME and no passwd entry
        v = ""
    return v if v in ("en", "zh") else detected()


def detected() -> Literal["en", "zh"]:
    """The computer's language."""
    from harmonify.system import host

    return _from_locale(host.ui_locale())
