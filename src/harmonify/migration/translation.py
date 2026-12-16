"""Translates the AI's own words for the Chinese report of a migration whose AI wrote English (one made before
migrations kept their language): one read-only session per finished run, each text masked first. Kept by a hash of
the text as the AI wrote it, so a rebuilt report reuses them. Advisory: whatever fails, the report goes on. Its
answers are discarded when the session changed the feature list or the project."""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from collections.abc import Callable
from typing import TYPE_CHECKING

from harmonify import config, masking, messages
from harmonify.ai import backend
from harmonify.migration import endings, features, inspection, log, records
from harmonify.migration.layout import Migration
from harmonify.system import files

if TYPE_CHECKING:
    from harmonify.migration.activity import State
    from harmonify.migration.inventory import Inventory

FILE = "report-zh.json"  # in records/
GOAL, TEXTS = "TRANSLATE-GOAL.md", "TRANSLATE-TEXTS.json"
HANG_SECONDS = 2 * 3600  # ends only a session that hangs: nothing translates again, so it is never cut short
CHANGED_LIST = "the translation changed the feature list"
CHANGED_PROJECT = "the translation changed the project"
STOPPED = "the run stopped during the translation"
BATCH = 50  # texts per answer file: a session stopped or ended keeps the batches it finished
LIMIT = 8 << 20  # bytes of records/report-zh.json read
# a translation can't hold control or bidi characters (a line that shows other than it copies); line breaks stay
UNSHOWN = re.compile(f"[\\x00-\\x09\\x0b-\\x1f\\x7f-\\x9f{messages.FORMAT}]")
LOG = log.logger("translation")
PKG = Path(__file__).resolve().parents[1]  # src/harmonify


def key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


# harmonify's own fixed English texts stored among the AI's words: a migration made in Chinese has no translation of
# them, so the report (report.facts.ai_text) and the screens (shown) look them up here
FIXED = frozenset((inspection.NO_ANSWER, inspection.BAD_EVIDENCE, inspection.NO_SIDES, inspection.FOUND,
                   "not in the original app", "no test account"))  # the last two: whys goal.md has the AI keep in English


def fixed(text: str) -> str | None:
    """One of FIXED in Chinese (report/zh.py), else None."""
    from harmonify.report import zh  # only texts: report.facts imports this module

    return zh.TEXT.get(text) if text in FIXED else None


def utf8(text: str) -> bool:
    """False for a text with a lone surrogate, which no UTF-8 file can hold."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def stored(m: Migration) -> dict[str, str]:
    """The translations kept so far, by key; {} when none or unreadable."""
    raw = files.read_beneath(m.records, FILE, LIMIT)
    try:
        d = json.loads(raw.decode("utf-8")) if raw else {}
    except (ValueError, RecursionError):
        return {}
    texts = d.get("texts") if isinstance(d, dict) else None
    return {k: v for k, v in texts.items() if isinstance(v, str)} if isinstance(texts, dict) else {}


_SHOWN: dict[Path, tuple[tuple[int, int], dict[str, str]]] = {}


def shown(m: Migration) -> Callable[[str], str]:
    """The AI's words as harmonify's screens show them: with Chinese chosen, the translation a finished run kept for
    the report or harmonify's own fixed texts (FIXED), else as written. The file is read again only when it changed."""
    if messages.language() != "zh":
        return lambda text: text
    path = m.records / FILE
    try:
        st = path.stat()
        at = (st.st_mtime_ns, st.st_size)
    except OSError:
        at = (0, -1)
    if (got := _SHOWN.get(path)) is None or got[0] != at:
        got = _SHOWN[path] = (at, stored(m))
    done = got[1]
    return lambda text: fixed(text) or done.get(key(text), text) if text.strip() else text


def reason(zh: Callable[[str], str], row: dict) -> str:
    """A row's reason through `zh`, keyed as the report keys it (report.facts._compared, _blocked_note). The reason is
    masked whole before it is cut into parts: a secret can hold the ": " or "->" its parts are cut at."""
    text = str(row.get("reason") or "")
    masked = masking.active().text(text)
    if row.get("state") == "blocked":
        name, why = features.blocked_name(masked), features.blocked_why(masked)
        head, parts, sep = "", [name, why] if name else [why], ": "
    elif row.get("state") == "works" and (prefix := next((p for p in WORKS if masked.startswith(p)), "")):
        why = masked[len(prefix):].strip()
        stock, arrow, own = why.partition("->")
        head, parts, sep = prefix + " ", [stock.strip(), own.strip()] if prefix == "native:" and arrow else [why], " -> "
    else:
        return zh(text)
    got = [zh(p) for p in parts]
    return head + sep.join(got) if got != parts else text


WORKS = ("better:", "native:", "existing:")  # report.facts._compared's order


def check(raw: object, sent: dict[str, str]) -> dict[str, str]:
    """The answer file's translations of `sent`, by id: only ids sent, each no longer than its English could need,
    its unshown characters taken out (the AI's answer is untrusted)."""
    out: dict[str, str] = {}
    for r in raw.get("texts", []) if isinstance(raw, dict) and isinstance(raw.get("texts"), list) else []:
        if (isinstance(r, dict) and isinstance(r.get("id"), str) and r["id"] in sent and r["id"] not in out
                and isinstance(r.get("zh"), str)):
            zh = UNSHOWN.sub("", r["zh"]).strip()
            if zh and len(zh) <= 2 * len(sent[r["id"]]) + 100 and utf8(zh):
                out[r["id"]] = zh
    return out


def run(m: Migration, inventory: Inventory, state: State) -> None:
    """Translates what the report needs, once per text. A stop keeps the batches answered, is recorded and raised; any
    other failure is recorded and logged, never raised (the report goes on without it), except the AI tool's sandbox
    refusals."""
    from harmonify.migration.agent_loop import Stopped
    from harmonify.report import render

    t0, timing = time.time(), {}
    texts: list[str] = []
    batches: list[list[str]] = []
    sent: dict[str, str] = {}
    guard: inspection.Guard | None = None
    snap = ""

    def keep(answers: dict[int, object]) -> int:
        got: dict[str, str] = {}
        for k, b in enumerate(batches, 1):
            got |= check(answers.get(k), {i: sent[i] for i in b})
        if new := {key(texts[int(i[1:]) - 1]): zh for i, zh in got.items()}:
            files.replace_beneath(m.records, FILE, json.dumps({"texts": stored(m) | new}, ensure_ascii=False)
                                  .encode("utf-8"))
        return len(got)

    def guarded() -> str:
        """Why the session's answers can't be used ("" when they can): the list put back, or the project changed. The
        before-file stays for `recover` when the list can't be put back."""
        if guard is None:
            return ""
        changed = guard.put_back()
        guard.end()
        return CHANGED_LIST if changed else CHANGED_PROJECT if endings.project_snapshot(m.work / "migrated") != snap \
            else ""

    try:
        inspection.recover(m)  # a code check that raised left its list to put back: never translated as it is
        have = stored(m)
        texts = [t for t in render.ai_texts(m) if key(t) not in have and utf8(t)]
        if not texts:
            return
        sent = {f"t{i}": masking.active().text(t) for i, t in enumerate(texts, 1)}
        if inventory.running():  # a list pass still holds the session slot
            return record(m, t0, "failed", inspection.STILL_MAKING, len(sent), 0, timing)
        state.activity.set("translate")
        files.make_beneath(m.data, "inventory")
        _clean(m)
        ids = list(sent)
        batches = [ids[k:k + BATCH] for k in range(0, len(ids), BATCH)]
        goal = (PKG / "agent/translate-goal.md").read_text(encoding="utf-8")
        files.replace_beneath(m.inventory, GOAL, goal.encode("utf-8"), 0o644)
        files.replace_beneath(m.inventory, TEXTS, json.dumps(
            {"batches": [{"batch": k, "texts": [{"id": i, "en": sent[i]} for i in b]} for k, b in enumerate(batches, 1)]},
            ensure_ascii=False, indent=1).encode("utf-8"), 0o644)
        builds = [r for r in records.read(m) if r.get("type") == "final-build"]
        guard = inspection.Guard(m, str(builds[-1].get("snapshot")) if builds else "", "translate")
        snap = endings.project_snapshot(m.work / "migrated")
        out = inventory.translate(len(batches), HANG_SECONDS)
        timing = out.timing
        if why := guarded():
            return record(m, t0, "discarded", why, len(sent), 0, timing)
        got = keep(out.answers)
        record(m, t0, "done" if got else "failed", "" if got else out.why or "no translation in its answer", len(sent),
               got, timing)
    except (Stopped, KeyboardInterrupt):
        timing = timing or inventory.stop()
        got = 0
        try:
            if not guarded():  # the batches answered before the stop
                got = keep({k: inventory.backend.inventory_answer(None, m.inventory / f"answer-{k}.json")
                            for k in range(1, len(batches) + 1)})
        except (Exception, SystemExit) as e:  # SystemExit: the list's lock busy
            LOG.warning(f"the translation's answers couldn't be kept after the stop: {e!r}")
        record(m, t0, "stopped", STOPPED, len(sent), got, timing)
        raise
    except (Exception, SystemExit) as e:  # ConfigError is a SystemExit
        timing = timing or inventory.stop()
        try:
            guarded()
        except (Exception, SystemExit) as g:
            LOG.warning(f"the feature list couldn't be put back after the translation: {g!r}")
        if isinstance(e, config.ConfigError) and e.key in backend.PROTECTION_ERRORS:
            raise
        record(m, t0, "failed", f"{type(e).__name__}: {e}", len(sent), 0, timing)
        LOG.warning(f"the translation ended with an error: {e!r}")
    finally:
        _clean(m)


def _clean(m: Migration) -> None:
    try:
        for name in (GOAL, TEXTS, "answer.json", *(p.name for p in m.inventory.glob("answer-*.json"))):
            files.unlink_beneath(m.inventory, name)
    except OSError as e:
        LOG.warning(f"the translation's files couldn't be removed: {e}")


def record(m: Migration, t0: float, state: str, why: str, sent: int, got: int, timing: dict) -> None:
    records.append(m, "translate", state=state, why=masking.active().text(why)[:200], sent=sent, translated=got,
                   start=records.utc(t0), end=records.utc(), **timing)
