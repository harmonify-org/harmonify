"""What a migration's builds hold its HarmonyOS project to: the lowest API level it supports and the build files no
AI session may change (PINNED). A migration made from harmonify's template gets the template's; one made into the
customer's own HarmonyOS project saves that project's at its creation in harmonify-data/records, which no AI session's
box writes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from harmonify.agent.hmfy import guards
from harmonify.system import files
from harmonify.toolchain.huawei import TEMPLATE

# restored before every build: no build plugin or registry the agent names (hvigorfile.ts stays the agent's: real
# migrations port build logic there)
PINNED = (".ohpmrc", "hvigor/hvigor-config.json5")
FOLDER = "records/build-baseline"  # in harmonify-data: PINNED as the customer's project had them, and MIN_API
MIN_API = "min-api"
LIMIT = 1 << 20


@dataclass(frozen=True)
class Baseline:
    """`min_api`: the level every built app must keep; None only for the first build of a customer's project, which
    learns it. `pinned`: the folder holding PINNED; a file missing there is the template's."""
    min_api: int | None = guards.MIN_API
    pinned: Path = TEMPLATE

    def file(self, rel: str) -> bytes:
        own = None if self.pinned == TEMPLATE else files.read_beneath(self.pinned, rel, LIMIT)
        return (TEMPLATE / rel).read_bytes() if own is None else own


def read(data: Path | None) -> Baseline:
    """The baseline saved in the migration's harmonify-data folder `data`; the template's when none is (or no
    folder is given: a build outside a migration, as the warm-up's)."""
    if data is None or not (folder := data / FOLDER).is_dir():
        return Baseline()
    try:
        level = int((files.read_beneath(folder, MIN_API, 16) or b"").decode("ascii"))
    except ValueError:  # saved only after the first build passed: a creation killed before it has none
        raise SystemExit(f"{folder / MIN_API} is missing or damaged: start this migration again") from None
    return Baseline(level, folder)


def keep(data: Path, project: Path) -> Baseline:
    """Saves `project`'s own PINNED files (links never followed) as `data`'s baseline, before its first build;
    returns it with no level yet."""
    folder = data / FOLDER
    for rel in PINNED:
        if (own := files.read_beneath(project, rel, LIMIT)) is not None:
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            (folder / rel).write_bytes(own)
    folder.mkdir(parents=True, exist_ok=True)
    return Baseline(None, folder)


def learned(data: Path, level: int) -> None:
    """The level the first build's app package named: what every later build must keep."""
    (data / FOLDER / MIN_API).write_text(str(level), encoding="ascii")

