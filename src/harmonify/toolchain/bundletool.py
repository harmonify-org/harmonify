"""Google's bundletool, pinned by checksum: it makes an App Bundle (.aab) the user gives with --app into one APK
(android.given). One jar, run with the Java harmonify uses for the HarmonyOS tools (bundletool needs Java 8)."""

from __future__ import annotations

from pathlib import Path

from harmonify import toolchain
from harmonify.toolchain import BUNDLETOOL, Tool

VERSION = "1.18.3"
URL = f"https://github.com/google/bundletool/releases/download/{VERSION}/bundletool-all-{VERSION}.jar"
SIZE, SHA256 = 32520401, "a099cfa1543f55593bc2ed16a70a7c67fe54b1747bb7301f37fdfd6d91028e29"  # the release's digest


def tool() -> Tool:
    return Tool(BUNDLETOOL, VERSION, "tool.bundletool", (("version", VERSION),), URL, SIZE, ("sha256", SHA256), "jar",
                SIZE)


def jar() -> Path:
    """The installed jar (toolchain.install puts it there)."""
    return toolchain.tools_dir() / BUNDLETOOL / VERSION / f"{BUNDLETOOL}.jar"
