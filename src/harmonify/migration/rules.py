"""Whether `harmonify migrate <project>` makes a new migration or continues one of this app's, the run settings a
migration records, and the reconcile of a continued one. decide() only reads, so every rule is tested without a
terminal. "This app" is index.same_app: the same app ID (or project folder), module and variant."""

from __future__ import annotations

import functools
import json
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from harmonify import config, toolchain
from harmonify.ai import backend as ai
from harmonify.android.project import Variant
from harmonify.messages import t
from harmonify.migration import index, layout, log, records
from harmonify.migration.index import View
from harmonify.migration.layout import Migration
from harmonify.toolchain import huawei, java
from harmonify.system import host

LOG = log.logger("rules")
SOURCE_FILES = "source-files.json"  # in records/: each project file's hash when the migration was made
BLOCKING = ("missing", "unavailable", "newer")  # a newest migration in these states stops migrate


def blocked(v: View) -> bool:
    """A migration migrate never continues or asks about: gone, a newer harmonify's, one of two copies, or under a
    name harmonify refuses (layout.bad_name). Its hint (cli/migrations.hint) says which."""
    return v.state in BLOCKING or v.twin is not None or layout.bad_name(v.entry.folder)


@dataclass(frozen=True)
class New:
    """A new migration. `unfinished`: this app's newest unfinished migration that could be continued instead."""
    unfinished: View | None = None


@dataclass(frozen=True)
class Continue:
    view: View


@dataclass(frozen=True)
class Ask:
    """The project changed since `view` was made; `changed` its changed files, None when that can't be told."""
    view: View
    changed: list[str] | None


@dataclass(frozen=True)
class Nothing:
    """--continue, but this app has no unfinished migration to continue."""


@dataclass(frozen=True)
class Blocked:
    """The newest migration of this app is missing, unavailable, newer or a duplicate: nothing goes on until the user
    says which."""
    view: View


Decision = New | Continue | Ask | Blocked | Nothing


AI_KEYS = ("ai", "login", "model", "effort")  # what a continue compares
TOOLS = ("tools_version", "tools_api", "tools_own_version")
TOOLS_READ = TOOLS[1:]  # read from today's tools on every continue: gone when unreadable today
# a migration keeps these from its creation; its login is the AI tool's live one
KEPT = ("ai", "model", "effort", "custom")  # custom: the customer's own AI service a run started with (ai.custom)


def current(name: str | None = None) -> dict[str, object]:
    """Today's run settings for a new migration with AI `name` (the `ai` setting when None), except the signing pair
    and bundle, which signing.choose gives; a value that can't be read is left out (doctor says why)."""
    name = name or config.get("ai")[0]
    try:
        login = ai.get(name).login_kind(None)  # "" while signed out or unknown: doctor says why
    except config.ConfigError:
        login = ""
    if name == "custom":  # the customer's own AI service: its model, its effort level ("": none) and the service
        from harmonify.ai import custom

        service = custom.current()
        settings: dict[str, object] = {"ai": name, "login": login, "model": service.model,
                                       "effort": custom.saved_effort(), "custom": service.record()}
    else:
        settings = {"ai": name, "login": login,
                    "model": config.get(f"{name}_model")[0], "effort": config.get(f"{name}_effort")[0]}
    settings |= tools_today()
    try:
        home = config.java_home()
        if (v := java.version(home)) and (major := java.major(v)):
            settings["java_version"] = major
        # the downloaded tools it uses, so `cache clean` never deletes them: Java when it is harmonify's
        settings["tools"] = [str(home)] if home.is_relative_to(toolchain.tools_dir()) else []
    except config.ConfigError:
        pass
    return settings


def ai_words(run: dict[str, object]) -> str:
    """A run's AI as status shows it: the AI and how it is billed (ai.how.*), the model and the effort."""
    name, login = str(run.get("ai") or "claude"), str(run.get("login") or "subscription")
    if name == "custom":  # its words name the model and the host, and the effort level asked for
        from harmonify.ai import custom

        b = ai.of({"run": run})
        return t("status.ai.custom", ai=t("config.value.custom"), how=b.how_words(login),
                 effort=custom.effort_words(str(run.get("effort") or ""), b.service.reported))  # type: ignore[attr-defined]
    words = t(f"config.value.{name}") + (", " + ai.get(name).how_words(login) if login in ai.LOGINS[1:] else "")
    return t("status.ai", ai=words, model=run.get("model", "?"), effort=run.get("effort", "?"))


def ai_change(recorded: dict[str, object], settings: dict[str, object]) -> dict[str, str] | None:
    """rules.ai_changed's words when the AI, login, model or effort `recorded` (claude and the subscription for an
    older record) differs from `settings`; None when the same or nothing was recorded."""
    keys = (*AI_KEYS, "custom")  # custom: the customer's own AI service, whose effort may be none
    was = {"ai": "claude", "login": "subscription"} | {k: x for k in keys if (x := recorded.get(k))}
    def said(run: dict[str, object], k: str) -> object:
        v = run.get(k) or ""  # a key added for the same custom service, or what it reported, is no change to say
        return {x: y for x, y in v.items() if x not in ("key", "reported")} if isinstance(v, dict) else v

    if (not (was.get("model") and (was.get("effort") or was.get("ai") == "custom"))
            or all(said(was, k) == said(settings, k) for k in keys)):
        return None
    return {"old": ai_words(was), "new": ai_words(settings)}


def kept_ai(m: Migration, run: dict[str, object]) -> tuple[dict[str, object], str | None]:
    """What a continue of `m` keeps from its recorded `run`: its AI, model and effort (Claude for an older record),
    except a model the AI tool refused in the last run, which becomes today's setting for that AI. The login is never
    kept: it is the AI tool's live one. Returns those and the refused model when it was replaced."""
    kept = {"ai": "claude"} | {k: run[k] for k in KEPT if run.get(k)}
    end = next((r for r in reversed(records.read(m)) if r.get("type") == "run-end"), {})
    if end.get("reason") == "model-unavailable" and kept.get("model") and kept["ai"] == "custom":
        from harmonify.ai import custom

        # the same service with its model's name put right: never another address or format than it started with
        was, now = custom.of_run(kept), custom.saved()
        if (now.url, now.format) == (was.url, was.format) and now.model and now.model != was.model:
            # the level chosen for the old model isn't the new one's: the one tested with it
            return kept | {"model": now.model, "custom": now.record(), "effort": custom.saved_effort()}, was.model
    elif end.get("reason") == "model-unavailable" and kept.get("model"):
        new = config.get(f"{ai.of({'run': kept}).name}_model")[0]
        if new != kept["model"]:
            return kept | {"model": new}, str(kept["model"])
    return kept, None


def reconcile(m: Migration, record: dict[str, object], settings: dict[str, object], switched: bool = False) -> list[str]:
    """Under `m`'s run lock, before a continued run: a recorded tools or Java version that differs from today's is
    replaced by it, one line each (no question while only one choice exists). The AI, model and effort stay as
    recorded (see kept_ai) unless `switched` (--ai), and the login is today's live kind. The record then holds what this
    run uses. Returns the lines; the caller shows them."""
    old = record.get("run")
    old = old if isinstance(old, dict) else None
    lines = []
    if old is not None and switched:
        was, now = ai_words(old), ai_words(settings)  # with billing and model: two custom services differ
        lines.append(t("rules.reconcile_ai", name=m.name, old=was, new=now))
        LOG.info(f"{m.name} ran on {was}; it now runs on {now}")
        old = {k: v for k, v in old.items() if k not in KEPT}
    elif old is not None:
        kept, refused = kept_ai(m, old)
        settings = {k: v for k, v in settings.items() if k not in KEPT} | kept
        if refused:
            tool = ai.of({"run": kept}).tool
            lines.append(t("rules.reconcile_model", name=m.name, old=refused, tool=tool, new=kept["model"]))
            LOG.info(f"{m.name} used the model {refused}, which {tool} can't use; it continues with {kept['model']}")
    lines += tools_lines(m.name, old or {}, settings)
    if old and old.get("java_version") and settings.get("java_version") and old["java_version"] != settings["java_version"]:
        lines.append(t("rules.reconcile_java", name=m.name, old=old["java_version"], new=settings["java_version"]))
        LOG.info(f"{m.name} used Java {old['java_version']}; it continues with {settings['java_version']}")
    if (run := _with_tools(old or {}, settings)) != old:
        layout.write_record(m, record | {"run": run})
    return lines


def tools_today() -> dict[str, object]:
    """Today's HarmonyOS tools as a run records them (TOOLS): the SDK platform version, its API and the tools' own
    version, each left out when it can't be read."""
    out: dict[str, object] = {}
    try:
        root = config.harmonyos_tools_dir()
        if tools := java.tools_version(root):
            out["tools_version"] = tools
        if (api := huawei.sdk_api(root)) is not None:
            out["tools_api"] = api
        if own := huawei.tools(root).version:  # the version setup and doctor name (26.0.0.621)
            out["tools_own_version"] = own
    except config.ConfigError:
        pass
    return out


def own_version(run: dict[str, object]) -> str | None:
    """A run's HarmonyOS tools by their own version (26.0.0.621), as setup, doctor and the report name them; None when
    not recorded, or when it doesn't belong to the run's platform version (an older harmonify, after a rollback,
    changed the tools and left it)."""
    own, platform = run.get("tools_own_version"), run.get("tools_version")
    ok = isinstance(own, str) and isinstance(platform, str) and (own == platform or own.startswith(platform + "."))
    return own if ok else None  # type: ignore[return-value]


def tools_change(old: dict[str, object], new: dict[str, object]) -> tuple[str, str] | None:
    """The (old, new) names of a run's HarmonyOS tools when they differ: their own versions when both runs have one
    (own_version), else the SDK platform versions."""
    a, b = own_version(old), own_version(new)
    if not (a and b):
        a, b = old.get("tools_version"), new.get("tools_version")  # type: ignore[assignment]
    return (str(a), str(b)) if a and b and a != b else None


def tools_lines(name: str, old: dict[str, object], settings: dict[str, object],
                changed: str = "rules.reconcile_tools") -> list[str]:
    """What a continue or `harmonify install` of migration `name` says when today's HarmonyOS tools (`settings`)
    differ from those its run `old` recorded: the version (`changed`'s words), and rules.tools_api_lower when today's
    SDK API is below the one its code was guarded for. A record without tools_api: today's platform version older
    than the recorded one (the two rise together)."""
    lines = []
    if names := tools_change(old, settings):
        lines.append(t(changed, name=name, old=names[0], new=names[1]))
        LOG.info(f"{name} used HarmonyOS tools {names[0]}; it continues with {names[1]}")
    was, now = old.get("tools_api"), settings.get("tools_api")
    before, today = str(old.get("tools_version") or ""), str(settings.get("tools_version") or "")
    if (isinstance(was, int) and isinstance(now, int) and now < was) or (was is None and huawei.newer(before, today)):
        lines.append(t("rules.tools_api_lower"))
        LOG.info(f"{name} was guarded on tools {before} (API {was}); it continues with {today} (API {now})")
    return lines


def _with_tools(old: dict[str, object], settings: dict[str, object]) -> dict[str, object]:
    """`old` with `settings` over it; a tools API or own version unreadable today never stays beside today's tools."""
    return {k: v for k, v in old.items() if k not in TOOLS_READ} | settings


def reconcile_tools(m: Migration, record: dict[str, object], settings: dict[str, object]) -> list[str]:
    """reconcile's HarmonyOS tools part alone, for a continue that only finishes (its final build and install): the
    lines, and the record's tools made today's. Nothing for a record without run settings."""
    old = record.get("run")
    if not isinstance(old, dict):
        return []
    lines = tools_lines(m.name, old, settings)
    if (run := _with_tools(old, {k: v for k, v in settings.items() if k in TOOLS})) != old:
        layout.write_record(m, record | {"run": run})
    return lines


def reconcile_ai(m: Migration, record: dict[str, object], settings: dict[str, object]) -> list[str]:
    """reconcile's --ai switch alone, for a finish whose code check is left: the AI, its login, model and
    effort become `settings`', with the line; the tools and Java stay as recorded, since nothing is rebuilt."""
    old = record.get("run")
    if not isinstance(old, dict):
        return []
    keys = (*AI_KEYS, "custom")
    return reconcile(m, record, {k: v for k, v in old.items() if k not in keys}
                     | {k: v for k, v in settings.items() if k in keys}, True)


def changed_files(old: dict[str, str], new: dict[str, str]) -> list[str]:
    """The paths added, removed or changed between two per-file hash lists, sorted, named as `new` has them. Paired
    in host.fold (Windows and macOS: a name in another case is the same file); on macOS a pair whose names differ in
    case counts as changed, as its fingerprint does (a rename aapt2 needs): compared in NFC, as the fingerprint is."""
    o, n = ({host.fold(p): (p, h) for p, h in d.items()} for d in (old, new))
    keep = sys.platform == "darwin"
    nfc = functools.partial(unicodedata.normalize, "NFC")
    return sorted((n.get(k) or o[k])[0] for k in o.keys() | n.keys()
                  if o.get(k, ("", ""))[1] != n.get(k, ("", ""))[1] or keep and nfc(o[k][0]) != nfc(n[k][0]))


def source_files(m: Migration) -> dict[str, str] | None:
    """The per-file hashes `m` recorded when it was made; None when it has none or they can't be read."""
    try:
        data = json.loads((m.records / SOURCE_FILES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ok = isinstance(data, dict) and all(isinstance(k, str) and isinstance(h, str) for k, h in data.items())
    return data if ok else None


def decide(project: Path | str, variant: Variant, fingerprint: tuple[str, dict[str, str]], *, cont: bool,
           views: list[View]) -> Decision:
    """This app's migrations among `views` (newest first). Without `cont` (--continue): always a new one, naming this
    app's newest unfinished one that could be continued (1). With it: the newest unfinished one, unless blocked (2),
    as it is (3) or after asking about the changed project (4); nothing when there is none (5)."""
    mine = [v for v in views if index.same_app(v.entry, project, variant)]
    unfinished = [v for v in mine if not index.finished(v)]
    if not cont:  # 1
        return New(next((v for v in unfinished if not blocked(v)), None))
    if not unfinished:  # 5
        return Nothing()
    newest = unfinished[0]
    if blocked(newest):  # 2: never an older one in its place
        return Blocked(newest)
    same = next((v for v in unfinished if v.entry.fingerprint == fingerprint[0] and not blocked(v)), None)
    if same is not None:  # 3
        return Continue(same)
    old = source_files(Migration(newest.entry.folder)) if newest.entry.fingerprint else None  # no fingerprint recorded
    return Ask(newest, None if old is None else changed_files(old, fingerprint[1]))  # 4
