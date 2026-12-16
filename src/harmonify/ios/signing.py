"""Signing the original iOS app for the customer's iPhone, outside the AI's box, where the keychain is.

The original is built unsigned (ios/build.py), then signed here with the customer's own Apple team, free or paid,
under a bundle ID of harmonify's (a free team can't sign the app's own) and the provisioning profile Xcode makes
for it. A profile is fetched by building harmonify's stub project (templates/ios-stub) with that bundle ID and the
App Groups the app asks for: Xcode registers both only from the project file, never from command-line settings
(measured). Profiles are kept in the settings folder, as a free team's last 7 days and a fetch takes a minute.
"""

from __future__ import annotations

import hashlib
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from harmonify import config
from harmonify.system import files
from harmonify.toolchain import xcode

STUB = Path(__file__).resolve().parent.parent / "templates" / "ios-stub"
GROUPS = "com.apple.security.application-groups"
KEYCHAIN = "keychain-access-groups"
# what an app is never let to ask for itself: its identity is harmonify's bundle ID on the customer's team. Its
# keychain (KEYCHAIN) is only its own group, so it never reaches the logins of other apps signed by the same team
OWN = ("application-identifier", "com.apple.developer.team-identifier")
PREFIXES = ("$(AppIdentifierPrefix)", "$(TeamIdentifierPrefix)")
VARIABLE = re.compile(r"\$[({]([A-Za-z0-9_]+)(?::[^)}]*)?[)}]")  # $(NAME), ${NAME}, $(NAME:modifier)
TEAM_PREFIX = re.compile(r"^[A-Z0-9]{10}\.")  # the app owner's team, in an identifier
EXTENSIONS = ("PlugIns", "Extensions", "Watch", "AppClips")  # never run beside the original on the phone
PLIST_LIMIT = 1 << 20  # an entitlements file or Info.plist, read where a build-fix agent may have written
MARGIN = timedelta(days=1)  # a profile with less left is fetched again: a run may outlast it


@dataclass(frozen=True)
class Signed:
    kept: list[str]  # the entitlements the app asked for and has
    dropped: list[str]  # the ones the team can't give (a free team: push, iCloud, ...)


def bundle_id(team: str, kind: Literal["original", "wda", "anchor"], original: str = "") -> str:
    """harmonify's bundle ID on the customer's team: the same for the same app, so a run reuses its profile."""
    base = f"dev.harmonify.{team.lower()}"
    return f"{base}.{hashlib.sha256(original.encode()).hexdigest()[:12]}" if kind == "original" else f"{base}.{kind}"


def requested(settings: dict, root: Path) -> dict:
    """The entitlements the app target asks for, from its build settings (xcodebuild -showBuildSettings -json): an
    unsigned build writes none. Variables are filled from the same settings; the team prefixes stay for for_team.
    Read only as one regular file under `root` (the build copy, which a build-fix agent writes): ValueError else."""
    name = settings.get("CODE_SIGN_ENTITLEMENTS", "")
    if not name:
        return {}
    path = os.path.normpath(os.path.join(settings.get("SRCROOT", ""), name))
    # Xcode may name the copy by its real path: either form of `root` is the same folder
    rel = next((r for top in (os.path.abspath(root), os.path.realpath(root))
                if not (r := os.path.relpath(path, top)).startswith("..")), None)
    data = None if rel is None else files.read_beneath(root, rel, PLIST_LIMIT, single=True)
    if data is None:
        raise ValueError(f"{name} isn't a file in the project")
    text = VARIABLE.sub(lambda m: m[0] if f"$({m[1]})" in PREFIXES else str(settings.get(m[1], m[0])),
                        data.decode("utf-8"))
    return plistlib.loads(text.encode("utf-8"))


def renamed_groups(asked: list[str], bundle: str) -> dict[str, str]:
    """Each App Group the app asks for, renamed under harmonify's bundle ID: group names are global, the app's own
    belong to its owner's team."""
    return {g: f"group.{bundle}.{n}" for n, g in enumerate(dict.fromkeys(asked), 1)}


def for_team(asked: dict, team: str, groups: dict[str, str]) -> dict:
    """`asked` (requested) as the customer's team can sign it: team prefixes are the team's, App Groups renamed."""

    def fix(v: object) -> object:
        if isinstance(v, str):
            for p in PREFIXES:
                v = v.replace(p, f"{team}.")
            return TEAM_PREFIX.sub(f"{team}.", groups.get(v, v))
        return [fix(x) for x in v] if isinstance(v, list) else v

    return {k: fix(v) for k, v in asked.items() if k not in OWN}


def _swap(v: object, groups: dict[str, str]) -> object:
    if isinstance(v, str):
        return groups.get(v, v)
    if isinstance(v, list):
        return [_swap(x, groups) for x in v]
    if isinstance(v, dict):
        return {k: _swap(x, groups) for k, x in v.items()}
    return v


def prepare(app: Path, bundle: str, groups: dict[str, str]) -> list[str]:
    """Makes the unsigned `app` the one harmonify signs: its extensions, watch app and App Clip out, harmonify's
    bundle ID, its App Group names renamed where its Info.plist names them (an app reads them from there), and the
    Files app's access to its Documents folder, where harmonify puts the run's test files. The names removed."""
    inside = app.resolve()
    for p in app.rglob("*"):  # a build-fix build made the app: codesign would work on what a link out of it names
        if p.is_symlink() and not p.resolve().is_relative_to(inside):
            raise config.ConfigError.keyed("ios_sign.failed", reason=f"{p.relative_to(app)} is a link out of the app")
    removed = []
    for sub in EXTENSIONS:  # a link there is removed itself, never followed (a build-fix build made the app)
        if (app / sub).is_dir() and not (app / sub).is_symlink():
            removed += [p.stem for p in sorted((app / sub).iterdir())]
        files.remove_tree(app, sub)
    if (data := files.read_beneath(app, "Info.plist", PLIST_LIMIT)) is None:
        raise config.ConfigError.keyed("ios_sign.failed", reason="the app's Info.plist isn't a file")
    info = _swap(plistlib.loads(data), groups)
    assert isinstance(info, dict)
    info |= {"CFBundleIdentifier": bundle, "UIFileSharingEnabled": True, "LSSupportsOpeningDocumentsInPlace": True}
    files.replace_beneath(app, "Info.plist", plistlib.dumps(info, fmt=plistlib.FMT_BINARY), mode=0o644)
    return removed


def _decoded(profile: Path) -> dict:
    """A profile's plist, out of its CMS envelope (Xcode made it: its signature isn't checked again)."""
    data = profile.read_bytes()
    start, end = data.find(b"<?xml"), data.find(b"</plist>")
    if start < 0 or end < 0:
        raise config.ConfigError.keyed("ios_sign.failed", reason=f"{profile.name} isn't a provisioning profile")
    return plistlib.loads(data[start:end + len(b"</plist>")])


def _run(argv: list[str], timeout: float = 120, **kw: object) -> subprocess.CompletedProcess[str]:
    x = xcode.installed()
    env = os.environ | ({"DEVELOPER_DIR": x.developer} if x else {})
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, env=env, **kw)


def _why(r: subprocess.CompletedProcess[str]) -> str:
    lines = [s.strip() for s in (r.stdout + r.stderr).splitlines() if s.strip()]
    errors = [s for s in lines if "error:" in s]
    return (errors or lines or [f"exit code {r.returncode}"])[0][:300]


def sign(app: Path, profile: Path, bundle: str, entitlements: dict) -> Signed:
    """Signs `app` (prepare's) with `profile`: the entitlements asked for (for_team's) the profile allows, plus its
    own identity and keychain group; nested frameworks and libraries first, innermost first."""
    prof = _decoded(profile)
    allowed, prefix = prof.get("Entitlements", {}), prof["ApplicationIdentifierPrefix"][0]
    ents: dict = {"application-identifier": f"{prefix}.{bundle}",
                  "com.apple.developer.team-identifier": prof["TeamIdentifier"][0],
                  "get-task-allow": bool(allowed.get("get-task-allow", False)), KEYCHAIN: [f"{prefix}.{bundle}"]}
    kept, dropped = [], []
    for k, v in entitlements.items():
        if k in OWN:
            continue
        if k == KEYCHAIN or k not in allowed:  # the app's own keychain groups: named in the report as left out
            dropped.append(k)
            continue
        if isinstance(v, list):  # each value the profile names, or its wildcard covers
            v = [x for x in v if any(x == a or (a.endswith("*") and x.startswith(a[:-1])) for a in allowed[k])]
            if not v:
                dropped.append(k)
                continue
        ents[k] = v
        kept.append(k)
    certs = {hashlib.sha1(c).hexdigest().upper() for c in prof.get("DeveloperCertificates", [])}
    ids = _run(["/usr/bin/security", "find-identity", "-v", "-p", "codesigning"], timeout=30).stdout
    identity = next((w[1] for w in (line.split() for line in ids.splitlines()) if len(w) > 1 and w[1] in certs), None)
    if identity is None:
        raise config.ConfigError.keyed("ios_sign.no_identity.macos")
    files.replace_beneath(app, "embedded.mobileprovision", profile.read_bytes(), mode=0o644)  # never through a link
    nested = sorted((p for p in app.rglob("*") if p.suffix in (".dylib", ".framework", ".xctest") and not p.is_symlink()),
                    key=lambda p: -len(p.parts))
    codesign = ["/usr/bin/codesign", "-f", "-s", identity, "--timestamp=none", "--generate-entitlement-der"]
    with tempfile.TemporaryDirectory() as tmp:
        ent_file = Path(tmp) / "app.entitlements"
        ent_file.write_bytes(plistlib.dumps(ents))
        for argv in [[*codesign, str(p)] for p in nested] + [[*codesign, "--entitlements", str(ent_file), str(app)],
                                                            ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)]]:
            if (r := _run(argv)).returncode != 0:
                raise config.ConfigError.keyed("ios_sign.failed", reason=_why(r))
    return Signed(kept, dropped)


def _cache(bundle: str) -> Path:
    return config.private_dir(config.config_dir() / "ios-profiles", own=True) / f"{bundle}.mobileprovision"


def _stub(tmp: Path, bundle: str, team: str, entitlements: dict) -> list[str]:
    """The stub project copied into `tmp` for `bundle` on `team`: xcodebuild's project arguments."""
    stub = tmp / "stub"
    shutil.copytree(STUB, stub)
    pbxproj = stub / "Stub.xcodeproj/project.pbxproj"
    pbxproj.write_text(pbxproj.read_text(encoding="utf-8").replace("@BUNDLE@", bundle).replace("@TEAM@", team),
                       encoding="utf-8")
    (stub / "Stub.entitlements").write_bytes(plistlib.dumps(entitlements))
    return ["-project", str(stub / "Stub.xcodeproj"), "-scheme", "Stub", "-configuration", "Debug"]


def fetch_profile(team: str, bundle: str, entitlements: dict, phone: str) -> Path:
    """A new profile for `bundle` on `phone` from Xcode, with the App Groups `entitlements` asks for, kept in the
    cache. The customer's Apple Account in Xcode signs in for it; Xcode registers the phone if it's new to the team."""
    with tempfile.TemporaryDirectory() as tmp:
        groups = {GROUPS: entitlements[GROUPS]} if entitlements.get(GROUPS) else {}
        dd = Path(tmp) / "dd"
        r = _run(["/usr/bin/xcodebuild", "build", *_stub(Path(tmp), bundle, team, groups), "-destination", f"id={phone}",
                  "-derivedDataPath", str(dd), "-allowProvisioningUpdates", "-allowProvisioningDeviceRegistration"],
                 timeout=600)
        made = dd / "Build/Products/Debug-iphoneos/Stub.app/embedded.mobileprovision"
        if r.returncode != 0 or not made.is_file():
            if "No Accounts" in r.stdout + r.stderr:
                raise config.ConfigError.keyed("ios_sign.no_accounts.macos")
            if "maximum App ID limit" in r.stdout + r.stderr:  # a free team: 10 new bundle IDs every 7 days
                raise config.ConfigError.keyed("ios_sign.app_id_limit.macos")
            raise config.ConfigError.keyed("ios_sign.failed", reason=_why(r))
        files.atomic_write(target := _cache(bundle), made.read_bytes(), mode=0o600, prefix=".profile-")
    return target


def _fits(prof: dict, entitlements: dict, phone: str) -> bool:
    expires = prof.get("ExpirationDate")
    if not isinstance(expires, datetime):
        return False
    expires = expires if expires.tzinfo else expires.replace(tzinfo=timezone.utc)
    return (expires - datetime.now(timezone.utc) > MARGIN and phone in prof.get("ProvisionedDevices", [])
            and set(entitlements.get(GROUPS, [])) <= set(prof.get("Entitlements", {}).get(GROUPS, [])))


def profile(team: str, bundle: str, entitlements: dict, phone: str) -> Path:
    """The kept profile for `bundle` while it fits (a day or more left, `phone` in it, the App Groups asked for),
    else a new one."""
    cached = _cache(bundle)
    try:
        if _fits(_decoded(cached), entitlements, phone):
            return cached
    except (OSError, ValueError, config.ConfigError):
        pass
    return fetch_profile(team, bundle, entitlements, phone)


def kept(bundle: str, phone: str) -> bool:
    """A profile for `bundle` is kept with a day or more left and `phone` in it."""
    try:
        return _fits(_decoded(_cache(bundle)), {}, phone)
    except (OSError, ValueError, config.ConfigError):
        return False


def teams() -> list[tuple[str, str, bool]]:
    """The Apple teams Xcode is signed in to (Settings > Apple Accounts): ID, name and whether it is a free one, from
    Xcode's own settings."""
    try:
        r = subprocess.run(["/usr/bin/defaults", "export", "com.apple.dt.Xcode", "-"], stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=30)
        accounts = plistlib.loads(r.stdout).get("IDEProvisioningTeamByIdentifier", {})
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    found = {t["teamID"]: (t["teamID"], str(t.get("teamName", t["teamID"])), bool(t.get("isFreeProvisioningTeam")))
             for v in accounts.values() if isinstance(v, list) for t in v if isinstance(t, dict) and t.get("teamID")}
    return sorted(found.values(), key=lambda team: team[1])


def stub_app() -> Path:
    """The stub app built unsigned, once per Xcode build and stub source: signed later as the anchor or as the
    original's wiper."""
    x = xcode.installed()
    made = hashlib.sha256(b"".join(p.read_bytes() for p in sorted(STUB.rglob("*")) if p.is_file())).hexdigest()[:8]
    folder = config.private_dir(config.config_dir() / "ios-stub", own=True) / f"{x.build or x.version if x else 'xcode'}-{made}"
    if (app := folder / "Stub.app").is_dir():
        return app
    with tempfile.TemporaryDirectory() as tmp:
        dd = Path(tmp) / "dd"
        r = _run(["/usr/bin/xcodebuild", "build", *_stub(Path(tmp), "dev.harmonify.stub", "", {}),
                  "-destination", "generic/platform=iOS", "-derivedDataPath", str(dd), "CODE_SIGNING_ALLOWED=NO"],
                 timeout=600)
        built = dd / "Build/Products/Debug-iphoneos/Stub.app"
        if r.returncode != 0 or not built.is_dir():
            raise config.ConfigError.keyed("ios_sign.failed", reason=_why(r))
        shutil.rmtree(folder, ignore_errors=True)
        shutil.copytree(built, folder / ".Stub.app", symlinks=True)
        os.replace(folder / ".Stub.app", app)
    return app


def anchor(team: str, phone: str) -> Path:
    """harmonify's own small app, signed for `phone`: kept installed so the iPhone keeps trusting the team."""
    bundle = bundle_id(team, "anchor")
    app = config.config_dir() / "ios-stub" / "anchor.app"
    shutil.rmtree(app, ignore_errors=True)
    shutil.copytree(stub_app(), app, symlinks=True)
    info = plistlib.loads((app / "Info.plist").read_bytes()) | {"CFBundleIdentifier": bundle}
    (app / "Info.plist").write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_BINARY))
    sign(app, profile(team, bundle, {}, phone), bundle, {})
    return app
