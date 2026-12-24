"""A fix's start: the blocked `account` rows written before account blocks had a kind (a login, or a named key)
get today's category, in one read-only session of the migration's AI tool with no phone and no build. Each saved
reason is sent once, masked; the answer is only the category and its name, and the reason's own words stay the
row's. A row with no valid answer stays as it was and is sent again in the next fix, and a sorted row has a kind, so
it is never sent again. Nothing of what was sorted is recorded: the `resort` record holds only the session's state,
time and tokens."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING

from harmonify import config, masking
from harmonify.ai import backend
from harmonify.migration import features, log, records
from harmonify.migration.layout import Migration
from harmonify.system import files

if TYPE_CHECKING:
    from harmonify.migration.inventory import Inventory

GOAL, ROWS, ANSWER = "RESORT-GOAL.md", "RESORT-ROWS.json", "answer.json"
SECONDS = 30 * 60  # ends only a session that hangs: the rows it didn't sort are sent again in the next fix
SORTS = ("account", "real", "agc", "backend", "other")  # today's categories a reason written before kinds can get
LOG = log.logger("resort")
PKG = Path(__file__).resolve().parents[1]  # src/harmonify


def unsorted(data: dict) -> list[dict]:
    """The blocked `account` rows written before kinds."""
    return [r for r in data["rows"] if r["state"] == "blocked" and features._category(r) == "account"
            and not features.account_kind(r)]


def _why(reason: str) -> str:
    """A reason's own words, after `account:`."""
    return reason.partition(":")[2].strip()


def check(raw: object, sent: dict[str, str]) -> dict[str, str]:
    """Each reason's new text from the answer, by id: its category and name (account with its kind, never one that
    isn't in SORTS) then the reason's own words as sent, checked as a new verdict's; the first answer for an id sent
    counts, anything else is left out."""
    out: dict[str, str] = {}
    for a in raw.get("reasons") if isinstance(raw, dict) and isinstance(raw.get("reasons"), list) else []:
        if not (isinstance(a, dict) and (i := a.get("id")) in sent and i not in out and isinstance(a.get("sort"), str)):
            continue
        sort, probe = a["sort"].strip(), "\x00"  # the sort alone: what follows it must be the row's own words
        try:
            category = features.blocked_category(f"{sort}: {probe}", new=True)[0]
        except ValueError:
            if not features.system_only(f"{sort}: {probe}"):
                continue
            category = "agc"  # a kit only Huawei's system apps get: kept as named, read as features.SYSTEM_ONLY
        if category in SORTS and features.blocked_why(f"{sort}: {probe}") == probe:  # no words of the AI's own
            out[i] = f"{category}{sort[len(sort.partition(':')[0]):]}: {sent[i]}"  # its category word as harmonify's
    return out


def run(m: Migration, inventory: Inventory) -> bool:
    """The re-sort, when there is anything to sort: one session, then each answered reason written to every row
    still blocked with it, in one change of the list. Whether a session ran (its record written, its tokens spent).
    Never raises but on a stop (re-raised after its record) and on the AI tool's sandbox refusals."""
    rows = unsorted(features.load(m.data))
    if not rows:
        return False
    reasons = list(dict.fromkeys(str(r["reason"]) for r in rows))
    sent = {f"r{k}": masking.active().text(_why(reason)) for k, reason in enumerate(reasons, 1)}
    t0, timing, got = time.time(), {}, 0
    try:
        files.make_beneath(m.data, "inventory")
        _clean(m)
        files.replace_beneath(m.inventory, GOAL, (PKG / "agent/resort-goal.md").read_bytes(), 0o644)
        files.replace_beneath(m.inventory, ROWS, json.dumps({"reasons": [{"id": i, "reason": r} for i, r in sent.items()]},
                                                            ensure_ascii=False, indent=1).encode("utf-8"), 0o644)
        out = inventory.resort(SECONDS)
        timing = out.timing
        answers = check(out.answers.get(1), sent)
        # the reason's own words unmasked: the answer only chose the category and its name, from the masked ones
        new = {reasons[int(i[1:]) - 1]: text[:len(text) - len(sent[i])] + _why(reasons[int(i[1:]) - 1])
               for i, text in answers.items()}
        with features.edit(m.data) as d:
            for r in d["rows"]:
                if r["state"] == "blocked" and (text := new.get(str(r.get("reason", "")))):
                    if r["verdicts"] and r["verdicts"][-1].get("reason") == r["reason"]:
                        r["verdicts"][-1]["reason"] = text  # the interactive fix reads the row as its last try left it
                    r["reason"] = text
                    got += 1
        record(m, t0, "done" if answers else "failed", "" if answers else out.why or "no category in its answer",
               len(sent), len(answers), timing)
    except KeyboardInterrupt:
        record(m, t0, "stopped", "stopped", len(sent), 0, timing or inventory.stop())
        raise
    except (Exception, SystemExit) as e:  # ConfigError is a SystemExit
        timing = timing or inventory.stop()
        if isinstance(e, config.ConfigError) and e.key in backend.PROTECTION_ERRORS:
            raise
        record(m, t0, "failed", f"{type(e).__name__}: {e}", len(sent), 0, timing)
        LOG.warning(f"the re-sort ended with an error: {e!r}")
    finally:
        _clean(m)
    LOG.info(f"the re-sort gave {got} rows today's category")
    return True


def _clean(m: Migration) -> None:
    try:
        for name in (GOAL, ROWS, ANSWER):
            files.unlink_beneath(m.inventory, name)
    except OSError as e:
        LOG.warning(f"the re-sort's files couldn't be removed: {e}")


def record(m: Migration, t0: float, state: str, why: str, sent: int, got: int, timing: dict) -> None:
    records.append(m, "resort", state=state, why=masking.active().text(why)[:200], sent=sent, sorted=got,
                   start=records.utc(t0), end=records.utc(), **timing)
