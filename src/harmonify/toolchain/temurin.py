"""Temurin, Adoptium's build of OpenJDK: the newest GA release of a major version, with its size and checksum, from
the Adoptium API's record of the asset (fetched in the download child, 15 s)."""

from __future__ import annotations

import json
import re
import sys

from harmonify import config
from harmonify.messages import t
from harmonify.toolchain import JAVA, Tool, get

API = ("https://api.adoptium.net/v3/assets/latest/{major}/hotspot?os={os}&architecture={arch}&image_type=jdk"
       "&vendor=eclipse")
VERSION = re.compile(r"[0-9][0-9A-Za-z.+_-]*")  # becomes a folder name


class NoRelease(config.ConfigError):
    """Adoptium publishes no build of this major (its answer is an empty list: 9, 10, 12 to 15; on macOS also a major
    with no Apple silicon build): no download can fix it, unlike a lookup that failed."""


def latest(major: int, windows: bool = sys.platform == "win32", mac: bool = sys.platform == "darwin") -> Tool:
    """macOS: Apple silicon's build (no Rosetta); a major without one raises java.no_macos (no network advice)."""
    archive = "zip" if windows else "tar.gz"
    what = t("tool.java", major=major)
    os_, arch = ("windows", "x64") if windows else ("mac", "aarch64") if mac else ("linux", "x64")
    body = get(API.format(major=major, os=os_, arch=arch), what)
    try:
        records = json.loads(body)
    except ValueError:
        records = None
    if records == [] and os_ == "mac":  # Adoptium has no Apple silicon build of this major
        raise NoRelease.keyed("java.no_macos", major=major)
    if records == []:
        raise NoRelease.keyed("download.failed", what=what, why="Adoptium publishes no build of it")
    try:
        record = records[0]  # type: ignore[index]
        pkg = record["binary"]["package"]
        # "jdk-17.0.21+9", but Java 8 is "jdk8u504-b01": no dash
        version, url, size = re.sub(r"^jdk-?", "", record["release_name"]), pkg["link"], pkg["size"]
        checksum = pkg["checksum"].lower()
        if not (VERSION.fullmatch(version) and isinstance(url, str) and isinstance(size, int) and size > 0
                and re.fullmatch(r"[0-9a-f]{64}", checksum) and pkg["name"].endswith("." + archive)):
            raise ValueError(record)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise config.ConfigError.keyed("download.failed", what=what,
                                       why="the Adoptium API gave an unexpected answer") from None
    return Tool(JAVA, f"temurin-{version}", "tool.java", (("major", major),), url, size, ("sha256", checksum),
                archive, 2 * size)  # unpacked: an estimate until the archive is open
