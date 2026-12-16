"""A lower-version copy of a built, unsigned HAP (`hmfy install --as-update`), installed first so the build installs
over it as an update. Only the copy changes, so a check stopped midway can't leave the project with a wrong version."""

from __future__ import annotations

import copy
import json
import shutil
import zipfile
from pathlib import Path

from harmonify.signing import CAP
from harmonify.system import files

# a plain zip up to 4 GiB, as the build writes it: hap-sign-tool can't read zip64, which zipfile writes past 2 GiB.
# zipfile reads the limit on each write, and this is harmonify's only zip writer
zipfile.ZIP64_LIMIT = (1 << 32) - 2

# entry name: the version code's path inside it
PATCHED = {"module.json": ("app", "versionCode"), "pack.info": ("summary", "app", "version", "code")}


def _lowered(raw: bytes, where: tuple[str, ...]) -> tuple[bytes, int]:
    """The entry with its version code lowered by one, and that old code."""
    if len(raw) > CAP:
        raise ValueError("over 1 MB")
    data = json.loads(raw.decode("utf-8"))
    node = data
    for key in where[:-1]:
        node = node.get(key) if isinstance(node, dict) else None
    code = node.get(where[-1]) if isinstance(node, dict) else None
    if not isinstance(node, dict) or type(code) is not int or code < 1:  # type(): a bool is an int
        raise ValueError(f"its version code is {code!r}, not a number above 0")
    node[where[-1]] = code - 1
    # beside the code in both files: a lowest updatable version above the new code would contradict it
    if type(low := node.get("minCompatibleVersionCode")) is int and low > code - 1:
        node["minCompatibleVersionCode"] = code - 1
    return json.dumps(data, ensure_ascii=False).encode("utf-8"), code


def lower_version(hap: Path, out: Path) -> int:
    """Copies `hap` to `out` with its version code lowered by one; returns the new code. A bad HAP raises ValueError;
    a full disk raises the OSError, which says nothing about the HAP."""
    codes: dict[str, int] = {}
    try:
        with zipfile.ZipFile(hap) as src, zipfile.ZipFile(out, "w") as dst:
            for info in src.infolist():
                if info.filename in PATCHED:
                    try:
                        with src.open(info) as f:
                            raw, codes[info.filename] = _lowered(f.read(CAP + 1), PATCHED[info.filename])
                    except ValueError as e:  # bad JSON or UTF-8 too
                        raise ValueError(f"{info.filename}: {e}") from e
                    dst.writestr(info, raw)
                else:  # streamed: an entry is never held whole in memory
                    with src.open(info) as f, dst.open(copy.copy(info), "w") as g:
                        shutil.copyfileobj(f, g)
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as e:  # encrypted or unknown compression
        if isinstance(e, OSError) and e.errno in files.NO_SPACE:
            raise
        raise ValueError(f"the built .hap can't be copied ({e})") from e
    if missing := sorted(PATCHED.keys() - codes.keys()):
        raise ValueError(f"the built .hap has no {' or '.join(missing)}")
    if len(set(codes.values())) != 1:
        raise ValueError(f"module.json and pack.info give different version codes ({codes})")
    return codes["module.json"] - 1
