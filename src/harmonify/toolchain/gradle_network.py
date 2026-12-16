"""Gradle's network: before every Gradle start, `prepare` places harmonify's init script in the Gradle user home's
init.d. The script reads the proxy from the build's own environment, so its settings hold no proxy and no secret: only
the Java trust store and the mirror table."""

from __future__ import annotations

import json
from pathlib import Path

from harmonify.system import files, network, trust

SCRIPT = Path(__file__).resolve().parent.parent / "templates/gradle/harmonify-network.init.gradle"
NAME = "harmonify-network"


def prepare(gradle_home: Path, project: Path, java_home: Path) -> None:
    """Writes the settings (the trust store of the build's own JDK at `java_home`; the mirrors only with China servers
    on) and the init script into init.d, each replaced only when it differs. `project` is not used yet."""
    folder = gradle_home / "init.d"
    folder.mkdir(parents=True, exist_ok=True)
    settings = {"trustStore": str(trust.java_truststore(java_home)),
                "mirrors": network.MAVEN if network.china() else {}}
    for name, data in ((f"{NAME}.json", (json.dumps(settings, indent=2) + "\n").encode()),
                       (f"{NAME}.init.gradle", SCRIPT.read_bytes())):
        try:
            same = (folder / name).read_bytes() == data
        except OSError:
            same = False
        if not same:
            files.atomic_write(folder / name, data, mode=0o644, prefix=f".{NAME}-")
