"""Which release harmonify is, read from its own version: each channel is a build of its own whose version says
which one it is, as Python's version rules write it: 0.48.0a20261215 is a nightly (its date after the a), 0.48.0b1 a
beta, 0.48.0 a stable release, and a .dev version a development build (0.0.0.dev0 one run from the source folder)."""

import importlib.metadata
import re

from harmonify.messages import language, render

VERSION = re.compile(r"(\d+\.\d+\.\d+)(?:a(\d{4})(\d\d)(\d\d)|b\d+|(\.dev\d+))?")


def label(version: str | None = None, lang: str | None = None) -> str:
    """The version as people read it, in `lang` (default: the user's): "0.48.0 Beta", "0.48.0 Nightly (2026-12-15)"."""
    if version is None:
        try:
            version = importlib.metadata.version("harmonify")
        except importlib.metadata.PackageNotFoundError:
            version = "0.0.0.dev0"
    lang = lang or language()
    if not (m := VERSION.fullmatch(version)):
        return version
    base = m[1]
    if m[5]:
        return render(lang, "channel.source") if base == "0.0.0" else render(lang, "channel.dev", version=base)
    if m[2]:
        return render(lang, "channel.nightly", version=base, date=f"{m[2]}-{m[3]}-{m[4]}")
    if "b" in version:
        return render(lang, "channel.beta", version=base)
    return base



def order(version: str) -> tuple[int, ...]:
    """A sort key: a version's development build, nightly and beta come before it, as Python's version rules say."""
    if not (m := VERSION.fullmatch(version)):
        return tuple(int(n) for n in re.findall(r"\d+", version))
    rank = 0 if m[5] else 1 if m[2] else 2 if "b" in version else 3
    return (*map(int, m[1].split(".")), rank, *map(int, re.findall(r"\d+", version[len(m[1]):])))
