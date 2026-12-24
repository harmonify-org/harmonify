"""Where each tool sits inside its folder: layout only. The per-OS file name comes from `host.tool`."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Literal

from harmonify.system import host


def jdk_home(folder: Path) -> Path:
    """A JDK's home: macOS's bundle layout (a Temurin, /Library/Java/JavaVirtualMachines/*) keeps it in Contents/Home."""
    return folder / "Contents/Home" if (folder / "Contents/Home").is_dir() else folder


def java(jdk: Path) -> Path:
    return host.tool(jdk / "bin" / "java")


def keytool(jdk: Path) -> Path:
    return host.tool(jdk / "bin" / "keytool")


def adb(sdk: Path) -> Path:
    return host.tool(sdk / "platform-tools/adb")


def emulator(sdk: Path) -> Path:
    return host.tool(sdk / "emulator/emulator")


def gradle(dist: Path) -> Path:
    """The Gradle program of an unpacked distribution (`gradle.bat` on Windows)."""
    return host.tool(dist / "bin" / "gradle")


def layout(tools: Path) -> Literal["clt", "deveco"]:
    """The HarmonyOS tools' layout: DevEco Studio keeps its command-line tools under `tools/` (hvigor, ohpm, node);
    the Command Line Tools under `bin/` and `tool/node`. A folder this account may not read counts as those."""
    return "deveco" if os.path.isdir(tools / "tools/hvigor") else "clt"


def ohpm(tools: Path) -> Path:
    return host.tool(tools / ("tools/ohpm/bin/ohpm" if layout(tools) == "deveco" else "bin/ohpm"))


def hvigorw(tools: Path) -> Path:
    return host.tool(tools / ("tools/hvigor/bin/hvigorw" if layout(tools) == "deveco" else "bin/hvigorw"))


def hvigor_dir(tools: Path) -> Path:
    """hvigor's own folder: hvigor and hvigor-ohos-plugin, each with its node_modules."""
    return tools / ("tools/hvigor" if layout(tools) == "deveco" else "hvigor")


def tools_of_hvigorw(program: Path) -> Path | None:
    """The tools folder holding `program` as its hvigorw (one found on PATH), in either layout: the folder with the SDK
    (DevEco Studio's `tools/hvigor/bin` would otherwise read as a Command Line Tools root at `tools/hvigor`)."""
    for up in (2, 4):
        root = program.parents[up - 1] if len(program.parents) >= up else None
        if root is not None and hvigorw(root) == program and os.path.isdir(root / "sdk/default"):
            return root
    return None


def node_dir(tools: Path) -> Path:
    """The folder holding the tools' node (and npm): DevEco Studio's in tools/node, on macOS (its only other OS) in
    its bin/ as node's own POSIX layout has it."""
    if layout(tools) == "deveco":
        return tools / ("tools/node" if sys.platform == "win32" else "tools/node/bin")
    return host.node_bin(tools)


def node(tools: Path) -> Path:
    return host.tool(node_dir(tools) / "node")


def npm(tools: Path) -> Path:
    return host.tool(node_dir(tools) / "npm")


def hdc(tools: Path) -> Path:
    return host.tool(tools / "sdk/default/openharmony/toolchains/hdc")


def node_program(home: Path) -> Path:
    """node in Node.js's own archive (toolchain.deveco_cli): `bin/node`, or `node.exe` at the top on Windows."""
    return home / ("node.exe" if sys.platform == "win32" else "bin/node")


def npm_cli(home: Path) -> Path:
    """npm's program in that archive, run with its node."""
    return home / ("node_modules" if sys.platform == "win32" else "lib/node_modules") / "npm/bin/npm-cli.js"


def required(kind: str, version: str, home: Path) -> list[Path]:
    """What a tool folder of `kind` and `version` must hold to be used (toolchain.complete); later kinds add theirs.
    An Android SDK package: its source.properties (its revision), and the program harmonify runs from it."""
    if kind == "java":
        return [java(jdk := jdk_home(home)), jdk / "release"]
    if kind == "harmonyos":
        return [hvigorw(home), home / "sdk/default/sdk-pkg.json"]
    if kind == "gradle-original":  # a Gradle distribution under gradle-original/wrapper/dists/<name>
        return [gradle(home)]
    if kind == "git":  # Portable Git: the agent's shell on Windows (system/git.py finds it)
        return [host.tool(home / "bin/bash")]
    if kind == "wda":  # WebDriverAgent's source (devices.wda)
        return [home / "WebDriverAgent.xcodeproj/project.pbxproj"]
    if kind == "node":
        return [node_program(home), npm_cli(home)]
    if kind == "deveco-cli":  # its starter, and the package it starts (npm installed it)
        return [home / "cli.js", home / "node_modules/@deveco/deveco-cli-common/dist/cli.js"]
    if kind == "bundletool":
        return [home / "bundletool.jar"]
    if kind == "android-sdk":
        program = {"platform-tools": [host.tool(home / "adb")], "emulator": [host.tool(home / "emulator")]}
        return [home / "source.properties", *program.get(version, [])]
    return []
