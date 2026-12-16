"""Huawei's DevEco CLI (the npm package @deveco/deveco-cli) and the Node.js 22 or newer it runs on (the HarmonyOS tools
carry Node 18), both pinned by checksum, every package under the CLI by deveco_cli_lock.json. No install script runs.
A new pin: both constants and a new lock file, made with `npm install --package-lock-only --ignore-scripts
--omit=dev` inside the unpacked package."""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from harmonify import config, toolchain
from harmonify.messages import Key
from harmonify.system import files
from harmonify.toolchain import DEVECO_CLI, NODE, Tool, paths

NODE_VERSION = "22.23.5"
NODE_FILES = {  # https://nodejs.org/dist/v22.23.5/SHASUMS256.txt: the file, its size, its SHA-256
    "linux": ("linux-x64.tar.gz", 56856114, "c54118104acc524633b5abe106bbf44a53126ec8b4e5fa105cb92b5d7de8a1a1"),
    "win32": ("win-x64.zip", 35630346, "4a191082e9706866830379d577d2cc8a50c776fcd9436a8d061b063ed0d9a0e3"),
    "darwin": ("darwin-arm64.tar.gz", 50004868, "e7131995759b61a0170b646010d2ad35a5d37b4cb0d471f3e8317eac6f742f3d"),
}
VERSION = "1.3.12"  # the first whose signing takes Hong Kong and Macau accounts too, not mainland China alone
REGISTRY = "https://registry.npmjs.org/"  # the lock file's
URL = f"{REGISTRY}@deveco/deveco-cli/-/deveco-cli-{VERSION}.tgz"
SIZE, SHA256 = 1775, "9d8462668c167babc888591f291c59dece089b3686c87edd1dafc51a9d3aa2cb"
LOCK = Path(__file__).with_name("deveco_cli_lock.json")
PACKAGES = 85 * 2**20  # what npm downloads for it (81 MB measured)
INSTALLED = 260 * 2**20  # its folder (158 MB), and npm's cache while it installs
# Node.js gives each address 250 ms to connect, and a far-away connection to Huawei's service takes longer: 5 of 12
# failed ("connect ETIMEDOUT"), none with 5 s. For DevEco CLI and for npm (NODE_OPTIONS)
PATIENT = "--network-family-autoselection-attempt-timeout=5000"
# one package is 48 MB, which npm's own 5-minute limit per file cuts off below 1.3 Mbit/s; these take 0.5 Mbit/s
NPM_FILE_SECONDS, NPM_SECONDS = 1500, 1800


def node_tool() -> Tool:
    name, size, sha = NODE_FILES[sys.platform]
    return Tool(NODE, f"v{NODE_VERSION}", "tool.node", (("version", NODE_VERSION),),
                f"https://nodejs.org/dist/v{NODE_VERSION}/node-v{NODE_VERSION}-{name}", size, ("sha256", sha),
                "zip" if name.endswith(".zip") else "tar.gz", 4 * size)


def cli_tool() -> Tool:
    return Tool(DEVECO_CLI, VERSION, "tool.deveco_cli", (("version", VERSION),), URL, SIZE, ("sha256", SHA256),
                "tar.gz", INSTALLED)


def download_size() -> int:
    """What installing both downloads, for the question."""
    return NODE_FILES[sys.platform][1] + PACKAGES


def _packages(node_home: Path, what: str) -> Callable[[Path], None]:
    """DevEco CLI's packages, installed into its unpacked folder exactly as the lock file names them (`npm ci`),
    through the proxy and with harmonify's certificates. npm's cache lives in that folder and goes afterwards: nothing
    lands in the user's ~/.npm, and nothing of the user's npm settings is read."""

    def install(home: Path) -> None:
        from harmonify.system import env as system_env, network

        shutil.copyfile(LOCK, home / "package-lock.json")
        cache = home / ".npm-cache"
        # npm's own settings only: a registry or a log folder in the customer's ~/.npmrc would send this install
        # elsewhere (a company registry without these packages fails it)
        env = network.child_env(system_env.allowed()) | {
            "npm_config_cache": str(cache), "npm_config_update_notifier": "false", "npm_config_registry": REGISTRY,
            "npm_config_fetch_timeout": str(NPM_FILE_SECONDS * 1000), "NODE_OPTIONS": PATIENT,
            "npm_config_userconfig": str(cache / "no-user-settings"),
            "npm_config_globalconfig": str(cache / "no-global-settings")}
        try:
            r = subprocess.run([str(paths.node_program(node_home)), str(paths.npm_cli(node_home)), "ci",
                                "--ignore-scripts", "--omit=dev", "--no-audit", "--no-fund"], cwd=home, env=env,
                               stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                               timeout=NPM_SECONDS)
        except subprocess.TimeoutExpired:
            raise config.ConfigError.keyed("download.failed", what=what, why=Key("download.no_answer")) from None
        finally:
            if cache.exists():
                files.remove_tree(cache)
        if r.returncode:  # npm's first error line (its code); its last only points to a log in the cache, gone by now
            errors = [line for line in r.stderr.splitlines() if line.startswith(("npm error", "npm ERR!"))]
            why = (errors or [f"npm exit {r.returncode}"])[0]
            raise config.ConfigError.keyed("download.failed", what=what, why=why)

    return install


def installed() -> tuple[Path, Path] | None:
    """(node, DevEco CLI's cli.js) once both are installed whole."""
    root = toolchain.tools_dir()
    node, cli = root / NODE / f"v{NODE_VERSION}", root / DEVECO_CLI / VERSION
    if toolchain.complete(node) and toolchain.complete(cli):
        return paths.node_program(node), cli / "cli.js"
    return None


def install() -> tuple[Path, Path]:
    """Downloads Node.js and DevEco CLI into the tool folder (the caller asked, and holds the shared lock); (node,
    DevEco CLI's cli.js). ConfigError.keyed with the download texts."""
    from harmonify.messages import t

    node = toolchain.install(node_tool(), ask=lambda question: True, asked=True)
    cli = cli_tool()
    if not toolchain.complete(toolchain.tools_dir() / DEVECO_CLI / VERSION):
        print(t("download.auto", what=cli.what(), size=toolchain.size(PACKAGES, up=True)), flush=True)
    home = toolchain.install(cli, ask=lambda question: True, asked=True, verify=_packages(node, cli.what()))
    return paths.node_program(node), home / "cli.js"
