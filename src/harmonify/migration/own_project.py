"""A migration that starts from the customer's own HarmonyOS project instead of harmonify's template: which projects
it takes, what its copy leaves out and gets back at the finish, its first build (which sets the baseline), and its
part of GOAL.md. The project's signing settings never go to the AI or into a build (they name key files and hold
their sealed passwords): they are kept in the baseline folder, which no AI session reads."""

from __future__ import annotations

import contextlib
import os
import shutil
import time
from pathlib import Path

from harmonify import config, signing, signing_material
from harmonify.agent.hmfy import guards
from harmonify.android import project as source_project
from harmonify.migration import finish, in_place, layout, log, project_signing, records
from harmonify.migration.layout import Migration
from harmonify.system import env as system_env
from harmonify.system import files, host, network
from harmonify.system.secret_store import SecretStoreError
from harmonify.toolchain import baseline, hvigor, json5

LOG = log.logger("scaffold")
PROFILE, APP, MODULE = "build-profile.json5", "AppScope/app.json5", "entry/src/main/module.json5"
GIVEN = "own-build-profile.json5"  # in the baseline folder: PROFILE as the project had it, for its signing settings
FIXED = "fix-build-profile.json5"  # in records/: PROFILE as a fix run found it, for the customer's own signing settings
LIMIT = 1 << 20
# an oh-package.json5 dependency that says the screens aren't ArkTS: the app is only these frameworks' shell
SHELLS = {"@rnoh/": "React Native", "@ohos/flutter_ohos": "Flutter"}
NAMES = {"react_native": "React Native", "flutter": "Flutter"}


def _text(root: Path, rel: str) -> str | None:
    data = files.read_beneath(root, rel, LIMIT)
    with contextlib.suppress(UnicodeDecodeError):
        return None if data is None else data.decode("utf-8")
    return None


def _shell(root: Path) -> str | None:
    if (kind := source_project.framework(root)) is not None:  # ohos/ or harmony/ inside a Flutter or React Native app
        return NAMES[kind]
    for rel in ("oh-package.json5", "entry/oh-package.json5"):
        for name in json5.strings_at(_text(root, rel) or "", "dependencies") or []:
            if (kind := next((v for k, v in SHELLS.items() if name.startswith(k)), None)) is not None:
                return kind
    return None


def accept(root: Path) -> str:
    """The bundle name of the HarmonyOS project at `root`. ConfigError (said to the user) for a folder harmonify
    can't add to: no HarmonyOS project readable as one, a Flutter or React Native shell, or no app module `entry`."""
    profile, app = _text(root, PROFILE), _text(root, APP)
    bundle = json5.string_at(app or "", "app", "bundleName")
    if profile is None or not bundle or json5.drop_signing(profile) is None or json5.ambiguous(profile) \
            or json5.ambiguous(app or ""):
        raise config.ConfigError.keyed("migrate.into_not_project", path=root)
    if (kind := _shell(root)) is not None:
        raise config.ConfigError.keyed("migrate.into_shell", path=root, kind=kind)
    if "entry" not in finish.modules(root) or json5.string_at(_text(root, MODULE) or "", "module", "type") != "entry":
        raise config.ConfigError.keyed("migrate.into_no_entry", path=root)
    return bundle


def into(record: dict[str, object]) -> dict[str, object] | None:
    """The record's `into`, None for a migration made from the template."""
    value = record.get("into")
    return value if isinstance(value, dict) and isinstance(value.get("bundle"), str) else None


def skips(record: dict[str, object]) -> bool:
    """Whether the migration skips features a code check finds the app already has (--skip-existing). Off by
    default: the code check can't see what only shows on a screen (measured: an icon, a rotation)."""
    own = into(record)
    return own is not None and own.get("skip_existing") is True


def prepare(data: Path, app: Path, bundle: str | None) -> str:
    """Makes the copy `app` ready for the AI: its PINNED files and PROFILE kept as given in the baseline folder, its
    signing settings and build output out, and `bundle` (the signing profile's) as its bundle name. Returns the
    project's own bundle name."""
    profile, app_json = _text(app, PROFILE) or "", _text(app, APP) or ""
    folder = baseline.keep(data, app).pinned
    (folder / GIVEN).write_text(profile, encoding="utf-8", newline="")
    files.replace_beneath(app, PROFILE, (json5.drop_signing(profile) or "").encode("utf-8"), 0o644)
    theirs = json5.string_at(app_json, "app", "bundleName") or ""
    if bundle and bundle != theirs:
        rebundle(app, bundle)
    finish.clean(app)
    return theirs


def rebundle(app: Path, bundle: str) -> None:
    """Sets the copy's bundle name, never through a link."""
    text = _text(app, APP)
    if text is not None and (new := json5.set_string(text, bundle, "app", "bundleName")) is not None:
        files.replace_beneath(app, APP, new.encode("utf-8"), 0o644)


def first_build(data: Path, app: Path) -> None:
    """Builds the project as given before any AI session: its lowest API is what every later build keeps. A project
    that doesn't build stops the migration (ConfigError), so no AI session is spent on it."""
    r = hvigor.build(app, base=network.child_env(system_env.allowed()),
                     held_to=baseline.Baseline(None, data / baseline.FOLDER))
    level = guards.hap_min_api(r.hap) if r.ok and r.hap else None
    if level is None:
        # one line: the screen escapes a value's line breaks (terminal.error_text)
        errors = " ".join(" ".join([*r.errors, *r.api]).split()) or "it made no app package"
        if r.errors[:1] == [hvigor.NO_RESULT] or r.errors[:1] == [hvigor.OHPM_FAILED] and finish.offline(
                "".join(r.errors[1:2])):  # as the final build tells them apart: not the code's fault
            raise config.ConfigError.keyed("migrate.into_no_build", detail=errors[-300:])
        raise config.ConfigError.keyed("migrate.into_build_failed", detail=errors[:800])
    baseline.learned(data, level)
    finish.clean(app)
    shutil.rmtree(app.parent / ".harmonify", ignore_errors=True)  # the build's scratch: its paths end with the setup


def _material(root: Path) -> dict[str, str] | None:
    """The signing config the project's `default` product chooses (the product harmonify builds)."""
    text = _text(root, PROFILE) or ""
    name = json5.product_signing(text)
    return json5.signing_material(text, name) if name else None


def names_signing(root: Path) -> bool:
    """Whether the project's default product names signing files."""
    return _material(root) is not None


def signing_files(root: Path, copy: Path | None = None) -> list[str]:
    """The files inside the project that its signing configs name, and DevEco Studio's `material` folder beside each
    key store (it opens the sealed passwords): never the AI's to read, whatever they are called. `copy` is read in
    the project's place, since DevEco Studio may have changed the project since it was copied."""
    top, at = host.canonical(root), copy or root
    return [rel for p in _signing_places(root, at) if p != top and p.is_relative_to(top)
            and os.path.lexists(at / (rel := p.relative_to(top).as_posix()))]


def _signing_places(root: Path, read: Path | None = None) -> list[Path]:
    """Each file the signing configs name and the material folder beside a key store, there or not."""
    out = []
    for member, path in json5.signing_paths(_text(read or root, PROFILE) or ""):
        out.append(host.canonical(root / path))  # as the file system names it: macOS opens another case all the same
        # by its own name on disk: a key store that is gone keeps the case it was typed in, its folder need not
        out += [host.canonical((root / path).parent / signing_material.NAME)] if member == "storeFile" else []
    return list(dict.fromkeys(out))


def signing_outside(root: Path, copy: Path | None = None) -> list[str]:
    """The signing files the project names outside it (DevEco Studio's own folder, a keys folder), there or not:
    hidden from every AI round."""
    top = host.canonical(root)
    return [str(p) for p in _signing_places(root, copy or root) if not p.is_relative_to(top)]


def own_signing(root: Path, bundle: str) -> signing.Choice | None:
    """The project's own signing files, with the passwords DevEco Studio sealed beside the key store, saved as files
    the user gave (never made the defaults). None when it names none, one is missing, or harmonify's checks refuse
    them: harmonify's own signing files sign then."""
    material = _material(root)
    if material is None:
        return None
    try:
        store, cert, profile = ((root / material[k]).resolve() for k in ("storeFile", "certpath", "profile"))
        store_pwd, key_pwd = (signing_material.decrypt(store.parent, material[k])
                              for k in ("storePassword", "keyPassword"))
        key = signing.save_key(store, material["keyAlias"], cert, key_pwd, store_pwd)
        saved = signing.save_profile(profile, key)
    except (KeyError, ValueError, OSError, signing.SigningSetupError, SecretStoreError) as e:
        LOG.info(f"the project's own signing files aren't used: {type(e).__name__}")
        return None
    if saved.bundle != bundle or signing.quick_check(key, saved):
        LOG.info("the project's own signing files aren't used: the profile is for another app or fails the check")
        return None
    return signing.Choice(key.kid, saved.pid, saved.bundle)


def _run_bundle(record: dict[str, object]) -> str:
    run = record.get("run")
    bundle = run.get("bundle") if isinstance(run, dict) else None
    return bundle if isinstance(bundle, str) else ""


def renamed(record: dict[str, object]) -> tuple[str, str] | None:
    """(the project's own bundle name, the signing profile's) when the migration's copy got another bundle name."""
    own = into(record)
    now = _run_bundle(record)
    return (str(own["bundle"]), now) if own is not None and now and now != own["bundle"] else None


def give_back(m: Migration, top: Path) -> None:
    """At the finish: the project's signing settings back in the delivered project at `top`, when the bundle name is
    still the project's own and nobody put others in. The withheld files stay out (a fix run would hand them to the
    AI); the report names them."""
    record = layout.open(m.folder)[1]
    folder, name = (m.records, FIXED) if into(record) is None else (m.data / baseline.FOLDER, GIVEN)
    given, now = _text(folder, name), _text(top, PROFILE)
    if given is None or now is None or renamed(record) is not None:
        return
    if (new := json5.restore_signing(now, given)) is not None:
        project_signing._replace(top, new)  # its temp file's name is the one a fix run's start removes
    elif name == FIXED:  # the AI's file can't take them (not JSON5, or signing of its own): beside the project, as
        # in_place.update keeps the customer's files, where no fix's start removes them; the end screen and report say so
        aside = f"{top.name}-your-signing-{time.strftime('%Y%m%d-%H%M%S')}.json5"
        os.replace(m.records / FIXED, m.folder / aside)
        records.append(m, "kept-signing", sync=True, kept=aside)
        return
    if name == FIXED:
        (m.records / FIXED).unlink(missing_ok=True)


def kept_signing(m: Migration) -> str:
    """The file beside the project holding the customer's signing settings give_back couldn't put back after the
    newest fix run; "" when there is none."""
    return str(next(reversed(in_place._since_fix(m, "kept-signing")), {}).get("kept", ""))


def keep_fixed(m: Migration, top: Path) -> None:
    """Before a fix run's finish updates the project at `top`: when the customer changed their signing settings
    during the fix too, the AI's file still replaces theirs, so their settings as they are now are kept for give_back
    instead. When the AI left the file alone, theirs stays and nothing is put back."""
    if not os.path.lexists(m.records / FIXED):
        return
    ai, theirs = in_place.changed(m, top, PROFILE)
    if ai and not theirs:
        return
    text = _text(top, PROFILE) if ai else None
    now = None if text is None else json5.drop_signing_under(text, project_signing._home())  # harmonify's out
    if ai and now is None:  # theirs isn't readable now: the settings the fix found are the last ones known
        return
    if now is not None and json5.has_signing(now):
        files.atomic_write(m.records / FIXED, now.encode("utf-8"), mode=0o600, prefix=".fixed-profile-")
    else:
        (m.records / FIXED).unlink()


def take_out(m: Migration, project: Path, write: bool = True) -> None:
    """Before a fix run gives `project` back to the AI: its signing settings out (their key files are the
    customer's, which the AI's build can't read), kept in FIXED for its finish. ConfigError when they can't be taken
    out, so the AI never starts on it. `write` False: only that check, while the user can still reach the file."""
    own = into(layout.open(m.folder)[1]) is not None
    if not os.path.lexists(project / PROFILE):
        return
    text = _text(project, PROFILE)
    twice = text is not None and json5.signing_ambiguous(text)  # which of the two DevEco Studio uses is unknown here
    if twice or text is None or (new := json5.drop_signing(text)) is None:
        if own or twice or text is not None and json5.has_signing(text):  # any other's broken file: the AI repairs it
            raise project_signing._unreadable(project)
        return
    if write and new != text:
        if not own and not os.path.lexists(m.records / FIXED):  # copy_in's: a continue's copy is the AI's
            # never in the baseline folder: one there makes every build ask for the baseline's level
            files.atomic_write(m.records / FIXED, text.encode("utf-8"), mode=0o600, prefix=".fixed-profile-")
        project_signing._replace(project, new)


def goal(m: Migration) -> bytes:
    """GOAL.md's part for a migration into the customer's own project, b"" for any other."""
    from harmonify.migration import source_platform
    from harmonify.migration.agent_loop import PKG

    try:
        record = layout.open(m.folder)[1]
    except config.ConfigError:  # no record yet: the creation writes it last, the run's first round writes GOAL.md again
        return b""
    own = into(record)
    if own is None:
        return b""
    changed = renamed(record)
    bundle = "" if changed is None else (
        f" harmonify set the bundle name to `{changed[1]}` in `AppScope/app.json5` (the signing profile's; it was "
        f"`{changed[0]}`): keep it, and where the code or another file names `{changed[0]}`, change it too.")
    left = own.get("withheld") if isinstance(own.get("withheld"), list) else []
    out = "" if not left else (
        "\n- harmonify left these files of the app out (keys, passwords): " + ", ".join(f"`{n}`" for n in left[:20])
        + ". Keep the code that uses them as it is; the user puts them back.")
    masked = own.get("replaced") if isinstance(own.get("replaced"), list) else []
    out += "" if not masked else (
        "\n- harmonify replaced secret values in " + ", ".join(f"`{n}`" for n in masked[:20])
        + " with placeholders: leave those values as they are.")
    text = source_platform.fill((PKG / "agent/goal-own.md").read_text(encoding="utf-8"), source_platform.recorded(m))
    return text.replace("{bundle}", bundle).replace("{left_out}", out).encode("utf-8")
