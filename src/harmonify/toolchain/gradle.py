"""Gradle for the Android build: harmonify's own copy of the distribution a project's wrapper names, in
`<tools_dir>/gradle-original/wrapper/dists/<name>-<hash>/`, never `gradlew` and never the user's unpacked one."""

from __future__ import annotations

import hashlib
import re
import urllib.parse
from collections.abc import Callable
from pathlib import Path

from harmonify import config, toolchain
from harmonify.messages import t
from harmonify.migration import log
from harmonify.toolchain import paths

NAME = re.compile(r"gradle-[0-9A-Za-z._-]+")  # a distribution's folder name (from its file name)
OFFICIAL = "https://services.gradle.org/distributions/"
LOG = log.logger("gradle")


def name(url: str) -> str:
    """The distribution's name from its address (`gradle-8.4-bin`); ValueError when it isn't a distribution's, or
    when it holds a login (never put on a command line or in a log)."""
    parts = urllib.parse.urlsplit(url)
    if parts.username or parts.password:
        raise ValueError("the wrapper's Gradle address holds a login, which harmonify doesn't download with")
    found = url.rstrip("/").rpartition("/")[2].removesuffix(".zip")
    if not url.endswith(".zip") or not NAME.fullmatch(found):
        raise ValueError("the wrapper's distributionUrl isn't a Gradle distribution's address")  # never the address:
        # a token in its query would reach the records and the report
    return found


def version(url: str) -> str:
    """`8.4` from `…/gradle-8.4-bin.zip` ("" when it can't be read)."""
    found = re.match(r"gradle-(.+?)(?:-(?:bin|all))?$", name(url)) if url.endswith(".zip") else None
    return found[1] if found else ""


class Refused(ValueError):
    """A distribution harmonify won't fetch: what the build-fix agent named in build-copy/'s wrapper (its text goes
    to the agent)."""


def key(url: str, sha256: str | None) -> str:
    """The distribution's folder name: its name and a hash of its address and the wrapper's checksum, so one name from
    another source never reuses a folder (`gradle-8.4-bin-1a2b3c4d5e6f`)."""
    digest = hashlib.sha256(f"{url}\n{(sha256 or '').lower()}".encode()).hexdigest()
    return f"{name(url)}-{digest[:12]}"


def folder_version(dist: Path) -> str:
    """The Gradle version of an unpacked distribution's folder (`8.4` from `gradle-8.4-bin-<12 hex>`); "" when it
    can't be read."""
    try:
        return version(re.sub(r"-[0-9a-f]{12}$", "", dist.name) + ".zip")
    except ValueError:
        return ""


def folder(url: str, sha256: str | None = None) -> Path:
    return toolchain.tools_dir() / toolchain.GRADLE_ORIGINAL / "wrapper" / "dists" / key(url, sha256)


def tool(url: str, sha256: str | None, size: int, folder_name: str | None = None) -> toolchain.Tool:
    return toolchain.Tool(toolchain.GRADLE_ORIGINAL, f"wrapper/dists/{folder_name or key(url, sha256)}", "tool.gradle",
                          (("version", version(url)),), url, size, ("sha256", sha256.lower()) if sha256 else None,
                          "zip", 3 * size)


def distribution(url: str, sha256: str | None, *, ask: Callable[[str], bool], asked: bool = False,
                 say: Callable[[str], object] = print) -> Path:
    """The unpacked distribution `url` names, downloaded once (the China mirror when on, the checksum always from the
    main source): the wrapper's `distributionSha256Sum`, else the `.sha256` beside a services.gradle.org file. Another
    host's file without one is downloaded as the server sends it, which `say` tells the user. Raises ValueError for an
    address that isn't a distribution's."""
    final = folder(url, sha256)
    if toolchain.complete(final):
        return final
    what = t("tool.gradle", version=version(url))
    given = sha256
    if not sha256 and url.startswith(OFFICIAL):
        sha256 = toolchain.get(url + ".sha256", what, 200).decode(errors="replace").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{64}", sha256):
            raise config.ConfigError.keyed("download.failed", what=what, why="its published checksum can't be read")
    if not sha256:
        host = urllib.parse.urlsplit(url).hostname or "?"  # never the whole address: a token may be in its path
        LOG.warning(f"Gradle {version(url)} from {host} has no published checksum: downloaded as the server sends it")
        say(t("download.no_checksum", host=host, version=version(url)))
    return toolchain.install(tool(url, sha256, toolchain.size_of(url, what), key(url, given)), ask=ask, asked=asked)


def program(dist: Path) -> Path:
    return paths.gradle(dist)
