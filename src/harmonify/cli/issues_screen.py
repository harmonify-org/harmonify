"""The interactive fix mode's screen: the issues of a finished migration at the left, the chosen issue's
thread with a box to type in at the right, under the live screen's own top line, bar and counts, with its Time and
Tokens pages beside it. `View` holds what is looked at and takes the keys; `frame` draws it as lines, as cli.live
does.

Every key that changes an issue only writes a record (harmonify.migration.issues): the run under the screen reads
them. So the screen works the same with no run yet (the list opened from files alone) and nothing typed is lost to
a stop. Every text from the project, the customer or the AI goes through `_safe`."""

from __future__ import annotations

import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from harmonify import masking, messages, terminal
from harmonify.android import withhold
from harmonify.cli import live, migrations
from harmonify.cli.live import MARKS, _lr, _reverse, _safe
from harmonify.messages import t
from harmonify.migration import features, finish, fix, interactive, issues, pause, records, talk, translation
from harmonify.migration import secrets as account_store
from harmonify.migration.activity import Activity, State, _sdk
from harmonify.migration.issues import Issue
from harmonify.migration.layout import Migration
from harmonify.system import files, secret_store
from harmonify.terminal import blocks

LIST = 42  # the list's columns beside the thread
TITLES = ("plan", "working", "open", "settled")  # the list's groups, in order
PICTURES = (".png", ".jpg", ".jpeg", ".webp", ".gif")
TEXTS = (".txt", ".md", ".log", ".json")
FILE_MAX = 20 << 20  # bytes of a file given with a message
MESSAGE_MAX = 4000  # characters of one message
FILES = "issue-files"  # in work/: what the customer attached, where the AI's session can read it


@dataclass
class Entry:
    """A row of the list: `key` names it (what the cursor and a typed text belong to)."""
    key: str
    line: str
    issue: Issue | None = None
    row: dict | None = None


class View:
    def __init__(self, m: Migration, state: State, steps: interactive.Steps | None = None):
        self.m, self.state, self.steps = m, state, steps
        self.at = "new"
        self.opened: set[str] = set()  # the groups shown with their features
        self.boxes: dict[str, str] = {}  # what is typed, kept with its issue
        self.drawn: tuple[str, list] = ("", [])  # the entry the last frame showed, and its numbered choices
        self.offered: dict[str, list] = {}  # those, as a box's first character was typed
        self.card: dict | None = None
        self.note = ""  # one line about the last key (a refusal), until the next key
        self.auto = False  # the customer asked for everything still open to be worked on without them
        self.wide_thread = True  # a narrow window: the thread (else the list)
        self.back = self.top = 0  # the thread's and the list's scroll
        self.steps_open: set[int] = set()  # the rounds whose steps are shown
        self.hidden_pause = ""  # the wait whose card was closed with Esc: its line stays
        self.wants_run = threading.Event()  # AI work was asked for while no run is on
        self.finishing = False
        self.named = ""  # the last message as the customer typed it, a file in it by its name alone
        self.accounts: list[account_store.Account] = []  # after a card given before the run started: its first
        self._read: tuple[tuple, dict, list[Issue]] = ((), features.empty(), [])
        self._steps: dict[int, list[tuple[str, str]]] = {}
        self._lock = threading.RLock()  # the keys' thread and the run's thread both read the list

    def load(self) -> tuple[dict, list[Issue]]:
        """The feature list and the issues, read again only when a file changed."""
        def stamp(p: Path) -> tuple[int, int]:
            try:
                st = os.stat(p)
                return st.st_mtime_ns, st.st_size
            except OSError:
                return 0, -1

        key = (stamp(self.m.data / features.FILE), stamp(self.m.records / issues.FILE))
        with self._lock:
            if key != self._read[0]:
                try:
                    data = features.load(self.m.data)
                except OSError:
                    return self._read[1], self._read[2]
                self._read = (key, data, issues.issues(data, issues.read(self.m)))
            return self._read[1], self._read[2]

    def running(self) -> bool:
        return self.steps is not None

    def bucket(self, issue: Issue) -> str:
        return "working" if issue.state in ("queued", "working") else issue.state

    def entries(self, width: int) -> list[Entry]:
        """The list's rows in order: the row that starts a new issue, the issues by who they wait for, an open
        group's features under it, then everything the migration closed, shut until it is opened."""
        data, found = self.load()
        by_id = {r["id"]: r for r in data["rows"]}
        zh = translation.shown(self.m)  # the AI's words in Chinese when a finished run translated them
        out = [Entry("new", " " + terminal.paint("+", "cyan") + " " + t("issues.new")), Entry("", "")]

        def feature(key: str, r: dict, indent: str, issue: Issue | None = None,
                    own: tuple[str, terminal.Colour] | None = None) -> Entry:
            mark, colour = own or _mark(r)
            when = live._clock(at) if (at := features.verdict_time(r)) and r["state"] != "open" else ""
            name = issue.name if issue is not None and issue.typed and key.startswith("i:") else zh(r["name"])
            left = f"{indent}{terminal.paint(mark, colour)} {terminal.paint(r['id'], 'grey')}  {_safe(name)}"
            return Entry(key, _lr(_dots(left, width - (6 if when else 0)), terminal.paint(when, "grey"), width), issue, r)

        for title in TITLES:
            got = [i for i in found if self.bucket(i) == title]
            if not got:
                continue
            name = t(f"issues.title.{title}" + ("_phone" if title == "working" and self._phone_wait() else ""))
            out.append(Entry("", terminal.paint(name, "bold") + "  " + terminal.paint(str(len(got)), "grey")))
            for i in got:
                key = f"i:{i.id}"
                mark, colour = self._issue_mark(i, by_id)
                if len(i.rows) > 1:
                    done = sum(by_id[r]["state"] in issues.SETTLED for r in i.rows)
                    count = f" ({len(i.rows)})" if done in (0, len(i.rows)) else \
                        " " + t("issues.count_of", done=done, n=len(i.rows))
                    arrow = terminal.paint("⌄ " if key in self.opened else "› ", "grey")
                    room = width - 5 - terminal._width(count)
                    out.append(Entry(key, f" {terminal.paint(mark, colour)} {arrow}{_dots(_safe(zh(i.name)), room)}"
                                     + terminal.paint(count, "grey"), i))
                    if key in self.opened:
                        out += [feature(f"f:{i.id}:{r}", by_id[r], "     ", i) for r in i.rows]
                elif i.rows:
                    out.append(feature(key, by_id[i.rows[0]], " ", i, (mark, colour)))
                else:
                    out.append(Entry(key, _dots(f" {terminal.paint(mark, colour)} {_safe(zh(i.name))}", width), i))
            out.append(Entry("", ""))
        owned = {r for i in found for r in i.rows}
        rest = [r for r in data["rows"] if r["id"] not in owned and r["state"] != "dropped"]
        if rest:
            arrow = terminal.paint("⌄ " if "rest" in self.opened else "› ", "grey")
            out.append(Entry("rest", arrow + terminal.paint(t("issues.rest"), "bold")
                             + terminal.paint(f" ({len(rest)})", "grey")))
            if "rest" in self.opened:
                out += [feature(f"r:{r['id']}", r, " ") for r in rest]
        return out

    def _issue_mark(self, issue: Issue, by_id: dict[str, dict]) -> tuple[str, terminal.Colour]:
        if issue.state == "plan":
            return "?", "yellow"
        if issue.state in ("queued", "working"):
            return "●", "cyan" if issue.state == "working" and self.running() else "grey"
        if issue.rows:
            return _mark(by_id[issue.rows[0]])
        return ("✓", "green") if issue.state == "settled" else ("○", "grey")

    def _phone_wait(self) -> bool:
        p = self.state.pause
        return p is not None and ("missing" in p.cause or p.cause in ("pin", "blocked", "storage", "replace"))

    def chosen(self) -> Entry:
        """The entry the cursor is on (the first when what it was on is gone)."""
        rows = [e for e in self.entries(LIST) if e.key]
        return next((e for e in rows if e.key == self.at), rows[0])

    def key(self, name: str) -> None:
        """A key typed on the screen. While a wait asks something, the arrows and the numbers are its own."""
        p = self.state.pause
        if p is not None and p.offers and self.hidden_pause != p.cause and self.card is None:
            return self.state.key(name)
        self.note = ""
        if self.finishing:
            return
        if self.card is not None:
            return self._card_key(name)
        if p is not None and self.hidden_pause != p.cause and name in ("esc", "enter"):
            self.hidden_pause = p.cause  # the card closes; its yellow line stays above the keys
            return
        box = self.boxes.get(self.at, "")
        if name in ("left", "right"):
            return self.state.key(name)
        if self.state.page != "run":
            return self.state.key(name)
        entry = self.chosen()
        if name in ("up", "down"):
            keys = [e.key for e in self.entries(LIST) if e.key]
            i = keys.index(entry.key)
            self.at, self.back = keys[max(0, min(i + (1 if name == "down" else -1), len(keys) - 1))], 0
        elif name in ("pageup", "pagedown"):
            self.back = max(0, self.back + (8 if name == "pageup" else -8))
        elif name == "tab":
            self.wide_thread = not self.wide_thread
        elif name == "ctrl-n":
            self.at, self.back = "new", 0
        elif name == "ctrl-a":
            _, found = self.load()
            going = sum(1 for i in found if i.state == "queued" and i.asked and i.asked.get("all") is True)
            n = going or sum(1 for i in found if i.state == "open")
            if n:
                self.card = {"kind": "stop_all" if going else "plan_all", "n": n}
        elif name == "ctrl-f" and self.fixable():
            self.card = {"kind": "fix_all", "n": issues.open_features(self.load()[0])}
        elif name == "ctrl-o":
            rounds = {r.get("round") for r in (entry.issue.thread if entry.issue else []) if r.get("type") == "step-end"}
            self.steps_open = set() if self.steps_open & rounds else self.steps_open | rounds  # type: ignore[arg-type]
        elif name == "ctrl-r" and entry.issue is not None and entry.issue.rows and entry.issue.state != "working":
            self._send(entry, t("issues.fixed_myself"), step="check")
        elif name == "ctrl-u" and entry.issue is not None and self.can_undo(entry.issue):  # the undo checks again
            self._do(lambda: issues.ask(self.m, entry.issue.id, "undo"))  # type: ignore[union-attr]
        elif name == " " and not box and (entry.key == "rest" or (entry.issue is not None and len(entry.issue.rows) > 1)):
            group = "rest" if entry.key == "rest" else f"i:{entry.issue.id}"  # type: ignore[union-attr]
            self.opened ^= {group}
            self.at = group
        elif entry.key == "rest":  # a heading: nothing to type there
            return
        elif name == "enter" and box.strip().isdecimal() and entry.key != self.at and self.at.startswith("i:"):
            self.boxes[self.at] = ""  # typed at an issue that left the list meanwhile: never a new issue
            self.note = t("issues.too_late")
        elif name == "enter" and box.strip().isdecimal() and entry.issue is not None and not entry.key.startswith("f:"):
            # a number on an issue is a choice, never a message: when the choices aren't the ones it was typed at on
            # the screen (a step started, a new plan came), nothing is sent
            self.boxes[self.at] = ""
            if self.offered.get(self.at) and self.options(entry) == self.offered[self.at]:
                self._pick(entry, int(box.strip()))
            else:
                self.note = t("issues.too_late")
        elif name == "enter" and box.strip():
            self._send(entry, box.strip())
        elif name == "backspace":
            self.boxes[self.at] = box[:-1]
        elif name == "esc":
            self.boxes[self.at] = ""
        # a space of any kind too: macOS puts a narrow no-break space in a screenshot's name ("10.00.00 AM")
        elif len(name) == 1 and (name.isprintable() or unicodedata.category(name) == "Zs") and len(box) < MESSAGE_MAX:
            if not box:
                self.offered[self.at] = self.drawn[1] if self.drawn[0] == self.at else []
            self.boxes[self.at] = box + name

    def fixable(self) -> bool:
        """"Work on everything still open" is offered while the AI has something to work on and no step is asked
        for or in progress: the customer's own steps come first."""
        data, found = self.load()
        return fix.anything(data) and not any(i.state in ("working", "queued") for i in found)

    def can_undo(self, issue: Issue) -> bool:
        """Ctrl+U is offered only where it can work: the newest finished fix of all issues, not undone, while its
        copy of the project is still kept (the sitting's). From the records and one look at the folder."""
        if not self.running() or (fix := interactive.last_fix(issue)) is None:
            return False
        _, found = self.load()
        undone = {r.get("round") for i in found for r in i.thread if r.get("type") == "undone"}
        newest = max((r.get("round") or 0 for i in found for r in i.thread
                      if r.get("type") == "step-end" and r.get("after") and r.get("ok") is True
                      and r.get("round") not in undone), default=0)
        first = fix.get("first") or fix.get("round")
        return fix.get("round") == newest and (self.m.records / interactive.SNAPSHOTS / str(first)).is_dir()

    def _do(self, act: object) -> bool:
        """An action that writes a record; a write that failed is said, and nothing came of it."""
        try:
            if self.steps is not None:  # a step being started sees the record, or starts before it: never between
                with self.steps.lock:
                    act()  # type: ignore[operator]
            else:
                act()  # type: ignore[operator]
        except OSError:
            self.note = t("issues.not_saved")
            return False
        _, found = self.load()
        if not self.running() and issues.jobs(found):
            self.wants_run.set()
        return True

    def options(self, entry: Entry) -> list[tuple[str, str]]:
        """What the numbers do on the chosen issue: (what it does, its words)."""
        issue = entry.issue
        if issue is None or entry.key.startswith("f:") or issue.state == "working":
            return []
        # the way back: a step that still waits in line is withdrawn, an own issue never worked on is removed
        fresh = issue.typed and not issue.build and not any(r.get("type") == "step-start" for r in issue.thread)
        back = [("remove", t("issues.option.remove"))] if fresh else []
        if issue.state == "queued":
            return [("cancel", t("issues.option.cancel")), *back]
        data, found = self.load()
        if any(i.build and i.state != "settled" and i.id != issue.id for i in found):
            return []  # the app doesn't build: that issue first
        if issue.state == "plan" and issue.plan:
            ways = [(f"way:{k}", _safe(w)) for k, w in enumerate(issue.plan.get("ways") or [], 1)]
            return [*ways, *([] if issue.build else [("close", t("issues.option.leave"))])]
        if issue.state == "open":
            rows = [r for r in data["rows"] if r["id"] in issue.rows]
            account = bool(rows) and all(r["state"] == "blocked" and fix._category(r) == fix.ASKED for r in rows)
            return [*([("account", t("issues.option.account"))] if account else []),
                    ("plan", t("issues.option.build" if issue.build else "issues.option.plan")),
                    *([("close", t("issues.option.leave"))] if issue.recorded and not issue.build and not fresh else []),
                    *back]
        return []

    def _pick(self, entry: Entry, n: int) -> None:
        options = self.options(entry)
        if not 1 <= n <= len(options) or entry.issue is None:
            return
        what, issue = options[n - 1][0], entry.issue
        if what == "account":
            from harmonify.migration import layout

            given = account_store.test_accounts(layout.open(self.m.folder)[1])
            # several given: the card says which one it takes the place of (_account)
            replaces = (given[0].get("label") or "") if len(given) > 1 else None
            self.card = {"kind": "account", "issue": self._key(issue), "user": "", "password": "", "field": 0,
                         "replaces": replaces}
            return
        key = self._key(issue)
        if key is None:
            return
        if what in ("cancel", "remove"):
            done: list[bool] = []

            def back() -> None:  # under the steps' lock: only while the step hasn't started meanwhile
                now = next((i for i in issues.issues(features.load(self.m.data), issues.read(self.m)) if i.id == key), None)
                if now is not None and now.state != "working":
                    issues.remove(self.m, key) if what == "remove" else issues.append(self.m, "cancelled", issue=key)
                    done.append(True)

            if self._do(back) and done and what == "remove":
                self.at = "new"
            if not done:
                self.note = t("issues.too_late")
            return
        elif what == "close":
            self._do(lambda: issues.close(self.m, key))
        elif what == "plan":
            self._do(lambda: issues.ask(self.m, key, "fix" if issue.build else "plan"))
        else:
            self._do(lambda: issues.ask(self.m, key, "fix", way=int(what.partition(":")[2])))
        self.at = f"i:{key}"

    def _key(self, issue: Issue) -> str | None:
        """The issue's recorded id: one read from the list is recorded as it is acted on."""
        if issue.recorded:
            return issue.id
        try:
            return issues.take(self.m, issue.rows)
        except OSError:
            self.note = t("issues.not_saved")
            return None

    def _send(self, entry: Entry, text: str, step: str = "") -> None:
        """The box's text as a message: a new issue, a report on a working feature, or words in an issue."""
        if masking.active().text(text) != text:  # a secret harmonify knows: never stored or sent
            self.note = t("issues.refused.secret")
            return
        text, attached, why = self._files(text)
        typed = self.named
        if why:
            self.note = why
            return
        saved: list[str] = []

        def act() -> None:
            if entry.key == "new":
                key = issues.new(self.m, text, attached, typed)
                issues.ask(self.m, key, "do", words=text)  # its own words: a later message never takes their place
            elif entry.key.startswith("r:") and entry.row is not None:
                key = issues.report(self.m, entry.row["id"], text, attached)
            else:
                assert entry.issue is not None
                rows = [entry.row["id"]] if entry.key.startswith("f:") and entry.row else entry.issue.rows
                key = entry.issue.id if entry.issue.recorded and rows == entry.issue.rows else \
                    issues.take(self.m, rows)
                if step:
                    issues.append(self.m, "message", issue=key, text=text, files=attached)
                    issues.ask(self.m, key, step)
                # the AI is working on this issue and its session takes messages: it reads this at its next step
                elif entry.issue.state == "working" and key == entry.issue.id and self.running() and self.state.talks:
                    issues.append(self.m, "message", issue=key, text=text, files=attached,
                                  said=talk.say(self.m, text, issue=key))
                else:
                    if not text.rstrip().endswith(("?", "？")):  # a report: what counted as done is open at once
                        issues.reopen(self.m, key, rows)
                    issues.say(self.m, key, text, attached)
            saved.append(key)

        if self._do(act):
            self.boxes[self.at] = ""
            self.at, self.back = f"i:{saved[0]}", 0

    def _files(self, text: str) -> tuple[str, list[str], str]:
        """(the message, the files it names copied where the AI can read them, why it can't be sent). A message that
        is only the path of a text file is that file's text: a problem written down elsewhere."""
        attached: list[str] = []
        self.named = text  # the customer's words with each file by its own name: never a local folder in a name
        for word, named in _paths(text):
            path = Path(os.path.realpath(os.path.expanduser(named)))  # the file itself, whatever a link is named
            kind = path.suffix.lower()
            if not path.is_file():
                return text, [], t("issues.refused.no_file", path=_safe(named))
            # the rules the AI's copy of the project is made under: by its name, and by what it holds (a JSON file
            # with a client secret, a private key in a text file)
            if withhold._kind(path.name, path, False) is not None:
                return text, [], t("issues.refused.kept_file", path=_safe(word))
            if path.stat().st_size > FILE_MAX:
                return text, [], t("issues.refused.big_file", path=_safe(word))
            if kind in TEXTS and text.strip() == word:
                body = path.read_text(encoding="utf-8", errors="replace")[:MESSAGE_MAX].strip()
                if masking.active().text(body) != body:
                    return text, [], t("issues.refused.secret")
                self.named = body
                return (body, [], "") if body else (text, [], t("issues.refused.no_file", path=_safe(word)))
            if kind not in (*PICTURES, *TEXTS):
                return text, [], t("issues.refused.file_kind", path=_safe(word))
            rel = f"{FILES}/{int(time.time())}-{len(attached) + 1}-{path.name}"  # two files of one name: both kept
            try:
                data = path.read_bytes()
                if kind in TEXTS and masking.active().text(text_ := data.decode("utf-8", "replace")) != text_:
                    return text, [], t("issues.refused.secret")
                files.make_beneath(self.m.work, FILES)
                files.replace_beneath(self.m.work, rel, data, 0o644)
            except OSError:
                return text, [], t("issues.not_saved")
            attached.append(rel)
            text, self.named = text.replace(word, rel), self.named.replace(word, path.name)
        return text, attached, ""

    def _card_key(self, name: str) -> None:
        card = self.card
        assert card is not None
        kind = card["kind"]
        if name == "esc":
            self.card = None
        elif kind == "fix_all" and name in ("1", "2", "enter"):
            self.card = None
            if name != "2":  # this sitting ends in order, then harmonify works on by itself
                self.auto = True
                self.steps.leaving.set() if self.steps is not None else self.wants_run.set()
        elif kind in ("plan_all", "stop_all") and name in ("1", "2", "enter"):
            _, found = self.load()
            if name != "2":
                self._do(lambda: issues.plan_all(self.m, found) if kind == "plan_all" else
                         issues.stop_plan_all(self.m, found))
                self.note = t("issues.stopped_all") if kind == "stop_all" else ""
            self.card = None
        elif kind == "leave" and name in ("1", "2", "3"):
            if name != "3" and self.steps is not None:
                _, found = self.load()
                try:
                    issues.stop_plan_all(self.m, found)  # leaving ends "plan all": what has no plan stays open
                except OSError:
                    pass
                if name == "2":
                    self.steps.cut.set()
                self.steps.leaving.set()
            self.card = None
        elif kind == "account":
            field = ("user", "password")[card["field"]]
            if name == "tab" or name in ("up", "down"):
                card["field"] = 1 - card["field"]
            elif name == "backspace":
                card[field] = card[field][:-1]
            elif name == "enter" and card["field"] == 0 and card["user"]:
                card["field"] = 1
            elif name == "enter" and card["user"]:
                self._account(card)
            elif len(name) == 1 and name.isprintable() and len(card[field]) < account_store.MAX_CHARS:
                card[field] += name

    def _account(self, card: dict) -> None:
        """The card's test account, in place of the first one given (others are kept): in this computer's password
        store, given to the run's relay (which types it; the AI never sees it) and masked everywhere from now on. Then
        the issue's features are checked again."""
        if (why := account_store.check_account(card["user"], card["password"])) is not None:
            card["why"] = t(why, what=t("start.what_user"))
            return
        from harmonify.migration import layout

        record = layout.open(self.m.folder)[1]
        mid = str(record.get("id", ""))
        first = next(iter(account_store.test_accounts(record)), {})
        account = account_store.Account(card["user"], card["password"], first.get("server", ""), first.get("label", ""))
        masking.active().pair(account.user, account.password, "secret.what.account", "store")
        try:
            accounts = [account, *account_store.get_accounts(mid)[1:]]
            account_store.put_accounts(mid, accounts)
        except secret_store.SecretStoreError as e:
            card["why"] = str(e)
            return
        self.accounts = accounts  # the run's start records the answer and reads it from the store
        if self.steps is not None and self.steps.relay is not None:
            self.steps.relay.accounts = accounts  # type: ignore[attr-defined]
        key = card["issue"]
        self.card = None
        if key is not None:
            self._do(lambda: (issues.append(self.m, "message", issue=key, text=t("issues.gave_account"), files=[]),
                              issues.ask(self.m, key, "check")))
            self.at = f"i:{key}"

    def stop(self) -> bool:
        """Ctrl+C a second time: leaving. True when the screen takes it (the run finishes up in order); False for
        the plain stop (no run yet, a wait in progress, or already finishing)."""
        if self.steps is None or self.finishing or self.state.pause is not None or self.steps.leaving.is_set():
            return False
        with self.steps.lock:  # a step either started before this (the card asks about it), or never starts
            if (current := self.steps.current) is not None:
                _, found = self.load()
                busy = next((i for i in found if i.id == current[0].issue), None)
                self.card = {"kind": "leave", "name": busy.name if busy else ""}
                return True
            self.steps.leaving.set()
        return True

    def steps_of(self, n: int) -> list[tuple[str, str]]:
        """What the AI did in round `n`, from its saved stream, as the live screen's list words it."""
        if n not in self._steps:
            act = Activity(self.m.work, _sdk(), self.state.activity.backend)
            act.devices = self.state.activity.devices
            try:
                with open(self.m.sessions / f"{n}.jsonl", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        act.feed(line)
            except OSError:
                pass
            self._steps[n] = [(e.key, live._place(e)) for e in act.history if e.key]
        return self._steps[n]

    def thread(self, entry: Entry, width: int) -> list[str]:
        P = terminal.paint
        data, found = self.load()
        by_id = {r["id"]: r for r in data["rows"]}
        code = self._code()
        zh = translation.shown(self.m)

        def wrap(text: str, colour: terminal.Colour | None = None) -> list[str]:
            return live._paint_rows([row for part in _safe(text).split("\\n") for row in terminal.wrap(part, width)], colour)

        def said(r: dict) -> list[str]:
            out = []
            if r.get("raised") != "customer" and (r["state"] != "open" or r["reason"]):
                reason = masking.active().text(r["reason"])  # whole, before its name is cut out
                # an account row's kind before its key's name: "login", "key: MAPS_API_KEY"
                parts = (features.account_kind({"reason": reason}), zh(features.blocked_name(reason)),
                         zh(features.blocked_why(reason))) if r["state"] == "blocked" else ()
                words_ = t(f"screen.state.{live._state(r)}") + (": " + ": ".join(p for p in parts if p)
                                                               if r["state"] == "blocked" else
                                                               ": " + translation.reason(zh, r) if r["reason"] else "")
                out += [P(t("issues.migration_said"), "grey"), *wrap(words_), ""]
            result, how = code.get(r["id"], ("", ""))
            if messages.has(key := "issues.code." + result.replace(" ", "_")):
                out += [P(t("issues.code_said"), "grey"), *wrap(t(key) + (" " + zh(how) if how else "")), ""]
            return out

        if entry.key == "new":
            return [P(t("issues.new"), "bold"), "", *wrap(t("issues.new.explain")), *wrap(t("issues.new.files")), "",
                    *wrap(t("issues.new.then"), "grey")]
        if entry.key == "rest":
            return [P(t("issues.rest"), "bold"), "", *wrap(t("issues.rest.explain"))]
        issue, row = entry.issue, entry.row
        if entry.key.startswith(("r:", "f:")) and row is not None:
            mark, colour = _mark(row)
            who = row["id"] if issue is None else t("issues.one_of", id=row["id"], n=len(issue.rows), name=_safe(zh(issue.name)))
            return [*wrap(zh(row["name"]), "bold"), _lr(P(who, "grey"), P(f"{mark} " + self._state_words(row), colour), width),
                    "", *said(row)]
        assert issue is not None
        mark, colour = self._issue_mark(issue, by_id)
        who = "" if issue.install else t("issues.from_you") if issue.typed else issue.rows[0] if len(issue.rows) == 1 else \
            t("issues.n_features", n=len(issue.rows))
        state = {"plan": t("issues.state.plan"), "queued": t("issues.state.queued"),
                 "working": t("issues.state.working" if self.running() else "issues.state.queued")}.get(
            issue.state) or (self._state_words(by_id[issue.rows[0]]) if issue.rows else t(f"issues.state.{issue.state}"))
        out = [*wrap(zh(issue.name), "bold"), _lr(P(who, "grey"), P(f"{mark} {state}", colour), width), "",
               *([*wrap(issue.install), ""] if issue.install else [])]  # whole: the name is cut
        if issue.rows:
            out += said(by_id[issue.rows[0]])
        said_ = {x.key: x for x in talk.messages(self.m)} if any(r.get("said") for r in issue.thread) else {}
        last_plan = max((k for k, r in enumerate(issue.thread) if r.get("type") == "step-end" and r.get("ok") is True
                         and (r.get("step") == "plan" or issues.ways(r))), default=-1)
        for k, r in enumerate(issue.thread):
            kind, at = r.get("type"), live._clock(records.seconds(r.get("t")))
            if kind == "message":
                got = said_.get(r.get("said")) if r.get("said") else None  # said to the step in progress
                mark = "" if got is None else "  " + (P("✓ " + t("screen.tell.read", time=live._clock(got.read)), "grey")
                                                      if got.read is not None else P("○ " + t("screen.tell.waiting"), "yellow"))
                out += [P(t("issues.you"), "bold") + "  " + P(at, "grey") + mark, *wrap(str(r.get("text") or "")),
                        *(P("▸ ", "grey") + _safe(f) for f in r.get("files") or []), ""]
            elif kind == "step-start" and k == len(issue.thread) - 1:
                out += self._working(str(r.get("step")), width, records.seconds(r.get("t")))
            elif kind == "step-end":
                out += self._ended(issue, r, k == last_plan and issue.state == "plan", width, wrap, by_id, at)
            elif kind == "closed":
                out += [P(t("issues.left"), "grey"), ""]
            elif kind == "undo-refused":
                out += [P(t("issues.undo_refused"), "yellow"), ""]
            elif kind == "undone":
                out += [P(t("issues.undone"), "yellow"), ""]
        options = self.options(entry)
        if issue.state == "queued" and issue.asked:
            out += [P("● " + (t("issues.waits.turn") if self.running() else t("issues.waits.start")), "grey"),
                    *(_number(k, words_) for k, (_, words_) in enumerate(options, 1)), ""]
        elif options and issue.state == "open":
            out += [*([P(t("issues.build_first"), "yellow"), ""] if issue.build else []),
                    *(_number(k, words_) for k, (_, words_) in enumerate(options, 1)),
                    P(t("issues.or_say"), "grey"), ""]
        elif issue.state == "open" and any(i.build and i.state != "settled" for i in found):
            out += [P(t("issues.build_blocks"), "yellow"), ""]
        if self.can_undo(issue):
            out += [P(t("issues.undo_hint"), "grey"), ""]
        return out

    def _code(self) -> dict[str, tuple[str, str]]:
        if not hasattr(self, "_code_answers"):
            self._code_answers = interactive.code_answers(self.m)
        return self._code_answers

    def _state_words(self, r: dict) -> str:
        return t("issues.state.your_way") if r.get("agreed") and r["state"] == "platform" else \
            t(f"screen.state.{live._state(r)}")

    def _working(self, step: str, width: int, since: float) -> list[str]:
        """The step in progress: what the AI does now, from the live screen's own list of its actions."""
        P = terminal.paint
        if not self.running():  # harmonify was closed during it: it starts again with the run
            return [P("● " + t("issues.waits.start"), "grey"), ""]
        out = [P("●", "cyan") + " " + P(t(f"issues.doing.{step}"), "bold")]
        for e in [e for e in self.state.activity.history if e.at >= since and e.key != "round"][-6:]:
            if e.key:
                place = _safe(live._place(e))
                out.append(terminal._cut(P("  · ", "grey") + _safe(t(f"now.{e.key}", device=self.state.simulator,
                                                                         xcode=self.state.xcode))
                                         + (P("  " + place, "grey") if place else ""), width))
        return [*out, ""]

    def _ended(self, issue: Issue, r: dict, current: bool, width: int, wrap: object, by_id: dict, at: str) -> list[str]:
        P = terminal.paint
        step, ok, answer = str(r.get("step")), r.get("ok") is True, r.get("answer") or {}
        n = r.get("round") if isinstance(r.get("round"), int) else 0
        out = []
        steps = self.steps_of(n) if n else []
        did = step
        if step == "do":  # shown as what it turned out to be: ways to choose from, a change, or an answer
            step = "plan" if issues.ways(r) else "fix" if r.get("after") else "answer"
            answer = {**answer, "found": answer.get("answer"), "summary": answer.get("answer")}
        if steps:
            is_open = n in self.steps_open
            out.append(_lr(P("● ", "grey") + t(f"issues.did.{did}"),
                           P(t("issues.steps", n=len(steps)) + (" ⌄" if is_open else " ›"), "grey"), width))
            if is_open:
                out += [terminal._cut(P("  · ", "grey") + _safe(t(f"now.{key}", device="", xcode=""))
                                      + (P("  " + _safe(place), "grey") if place else ""), width) for key, place in steps]
            out.append("")
        if not ok:
            if r.get("again") is True:
                return [*out, P(t("issues.cut_off"), "grey"), ""]
            why = {"stopped": "issues.failed.stopped", "no answer": "issues.failed.no_answer"}.get(
                str(r.get("why")), "issues.failed.crash")
            return [*out, *wrap(t(why if did != "plan" or r.get("why") == "stopped" else "issues.failed.no_plan"),  # type: ignore[operator]
                                "yellow"), ""]
        if step == "plan":
            out += [P(t("issues.found"), "bold" if current else "grey"),
                    *wrap(str(answer.get("found") or ""), None if current else "grey"), ""]  # type: ignore[operator]
            ways = answer.get("ways") or []
            if current:
                out += [P(t("issues.no_change_yet"), "grey"),
                        *(row for k, (_, words_) in enumerate(self.options(Entry("", "", issue)), 1)
                          for row in _number_rows(k, words_, width)),
                        P(t("issues.or_say"), "grey"), ""]
            else:
                out += [*(row for k, w in enumerate(ways, 1) for row in wrap(f"{k}. {w}", "grey")), ""]  # type: ignore[operator]
        elif step == "answer":
            out += [P(t("issues.ai"), "bold"), *wrap(str(answer.get("answer") or "")), ""]  # type: ignore[operator]
        else:
            states = r.get("states") if isinstance(r.get("states"), dict) else {}
            got = set(states.values())
            agreed = any(by_id.get(i, {}).get("agreed") for i in states)
            title, colour = (t("issues.result.builds"), "green") if issue.build and r.get("builds") is True else \
                (t("issues.result.no_build"), "red") if issue.build else \
                (t("issues.result.installs"), "green") if issue.install and not issue.rows and issues.went_in(issue) else \
                (t("issues.result.not_installed"), "yellow") if issue.install and not issue.rows else \
                (t("issues.result.your_way"), "blue") if got <= {"platform", "works"} and agreed else \
                (t("issues.result.works"), "green") if got == {"works"} else \
                (t("issues.result.platform"), "blue") if got and got <= {"platform", "works"} else \
                (t("issues.result.partly"), "yellow") if "blocked" in got and got & set(issues.SETTLED) else \
                (t("issues.result.blocked"), "red") if "blocked" in got else (t("issues.result.differs"), "yellow")
            out += [_lr(P(title, colour), P(at, "grey"), width), *wrap(str(answer.get("summary") or ""))]  # type: ignore[operator]
            changed = r.get("changed") or []
            if changed:
                out.append(P(terminal._cut((t("issues.changed", n=len(changed)) if len(changed) > 1 else
                                            t("issues.changed_one")) + " " + ", ".join(map(_safe, changed[:4]))
                                           + ("…" if len(changed) > 4 else ""), width), "grey"))
            if answer.get("checked"):
                out.append(P(terminal._cut(t("issues.also_checked") + " " + ", ".join(map(_safe, answer["checked"])),
                                           width), "grey"))
            out.append("")
        if r.get("taken_back"):
            out += [*wrap(t("issues.taken_back"), "yellow"), ""]  # type: ignore[operator]
        return out


KINDS = "|".join(x[1:] for x in (*PICTURES, *TEXTS))
START = r"(?:~[/\\]|/|[A-Za-z]:[/\\])"  # how a path plainly starts: ~/, / or a drive
PICTURE = re.compile(r"\.(?:" + "|".join(x[1:] for x in PICTURES) + r")$", re.I)
# a path in a message: quoted (a terminal quotes a dragged file), else from its start to a picture's or text file's
# ending, spaces escaped with a backslash (macOS) or plain (a screenshot's default name)
QUOTED = re.compile(r"""(["'])(""" + START + r"""[^"'\n]+)\1""")
# only where a path can start: never inside "entry/src/x.json" or "https://…", but right after Chinese text
EDGE = r"(?<![A-Za-z0-9_.~:/\\-])"
PLAIN = re.compile(EDGE + START + r"(?:\\ |\S)*")
SPACED = re.compile(EDGE + START + r"[^\n\"']*?\.(?:" + KINDS + r")\b", re.I)


def _paths(text: str) -> list[tuple[str, str]]:
    """The files a message names, as (the words in the message, the path). A path that exists counts wherever it
    starts. One that doesn't counts only when it ends as a picture does and starts where a word does (the start of
    the message, after a space, a quote or a bracket): the screenshot the customer meant to add, said at once. Any
    other missing path is words: "~1.5 s", "/index.html", "9:30.", a pasted error naming a file on the phone
    ("cannot open /data/…/cache.json"), a project file named in a Chinese sentence."""
    out, rest = [], text
    for hit in QUOTED.finditer(text):  # "/settings" in quotes is a word, as it is without them
        if os.path.isfile(os.path.expanduser(hit[2])) or PICTURE.search(hit[2]):
            out.append((hit[0], hit[2]))
            rest = rest.replace(hit[0], " ")
    at = 0
    while (hit := PLAIN.search(rest, at)) is not None:
        word = hit[0].rstrip(".,;:!?)")
        # text that follows the file's ending with no space (Chinese has none: "见/…/shot.png，谢谢") isn't the path
        if (cut := re.match(r"(?:\\ |\S)*?\.(?:" + KINDS + r")(?![A-Za-z0-9_.\\/-])", word, re.I)) is not None:
            word = cut[0]
        long = SPACED.match(rest, hit.start())
        named = word.replace("\\ ", " ")
        # a name with spaces that is a file: plain, or escaped with a backslash but for a space of another kind
        if long is not None and long[0] != word and os.path.isfile(os.path.expanduser(long[0].replace("\\ ", " "))):
            word, named = long[0], long[0].replace("\\ ", " ")
        starts_a_word = hit.start() == 0 or rest[hit.start() - 1] in " \t\n([{<\"'"
        if os.path.isfile(os.path.expanduser(named)) or (PICTURE.search(named) and starts_a_word):
            out.append((word, named))
        at = hit.start() + max(len(word), 1)
    return out


def _mark(r: dict) -> tuple[str, terminal.Colour]:
    return MARKS[live._state(r)]


def _dots(text: str, width: int) -> str:
    return text if terminal._width(text) <= width else terminal._cut(text, width - 1) + terminal.paint("…", "grey")


def _number(k: int, text: str) -> str:
    return (f"\x1b[7m {k} \x1b[0m" if terminal._coloured() else f"[{k}]") + " " + text


def _number_rows(k: int, text: str, width: int) -> list[str]:
    first, *more = terminal.wrap(text, max(width - 4, 8))
    return [_number(k, first), *("    " + row for row in more)]


def _head(view: View, width: int) -> list[str]:
    """The live screen's top line, its bar and its counts; no steps line."""
    state = view.state
    counts = state.so_far()
    state.estimated = False  # how long it takes is up to what the customer asks for
    line = blocks.counts_line(counts, final=False, width=width, lead="", own=" ") if counts is not None else ""
    return [*live._chips(state, width), "", live._bar(state, width), *line.split("\n"), ""]


def _box(view: View, entry: Entry, width: int) -> list[str]:
    """The box to type in: one line between two thin rules, growing with the text; under it the issue's own keys."""
    P = terminal.paint
    text = view.boxes.get(view.at, "")
    hint = t("issues.hint.new") if entry.key == "new" else t("issues.hint.pick") if view.options(entry) else \
        t("issues.hint.rest") if entry.key == "rest" else t("issues.hint.working") if entry.key.startswith("r:") else \
        t("issues.hint.say")
    cursor = "\x1b[7m \x1b[0m" if terminal._coloured() and int(time.time() * 2) % 2 == 0 else " "
    rule = P("─" * width, "grey")
    if entry.key == "rest":  # a heading: no box, only what Space does
        return [rule, P(terminal._cut(hint, width), "grey"), rule,
                P(terminal._cut(f"{t('issues.key.space')} {t('issues.key.features')}    Ctrl+N {t('issues.key.new')}",
                                width), "grey")]
    if not text:
        body = [P("› ", "cyan") + cursor + " " + P(terminal._cut(hint, width - 5), "grey")]
    else:
        rows = terminal.wrap(_safe(text), width - 3)[-6:]
        body = [(P("› ", "cyan") if k == 0 else "  ") + row + (cursor if k == len(rows) - 1 else "")
                for k, row in enumerate(rows)]
    issue = entry.issue
    keys = [("Enter", t("issues.key.send"))]
    if issue is not None and any(r.get("type") == "step-end" for r in issue.thread):
        keys.append(("Ctrl+O", t("issues.key.steps")))
    if entry.key == "rest" or (issue is not None and len(issue.rows) > 1):
        keys.append((t("issues.key.space"), t("issues.key.features")))
    if issue is not None and issue.rows and issue.state != "working":
        keys.append(("Ctrl+R", t("issues.key.fixed")))
    if issue is not None and view.can_undo(issue):
        keys.append(("Ctrl+U", t("issues.key.undo")))
    keys.append(("Ctrl+N", t("issues.key.new")))
    return [rule, *body, rule, P(terminal._cut("    ".join(f"{k} {w}" for k, w in keys), width), "grey")]


def _keys(view: View, width: int, wide: bool) -> list[str]:
    """The key line as the live screen writes it, with the command to come back at its right end."""
    def key(name: str, what: str) -> str:
        return terminal.paint(name, "bold") + " " + terminal.paint(what, "grey")

    _, found = view.load()
    going = sum(1 for i in found if i.state == "queued" and i.asked and i.asked.get("all") is True)
    run = view.state.page == "run"
    parts = [key("←→", t("issues.key.pages")), key("↑↓", t("issues.key.issues" if run else "screen.key.scroll")),
             *([key("Ctrl+A", t("issues.key.stop_all", n=going) if going else t("issues.key.plan_all"))] if run else []),
             *([key("Ctrl+F", t("issues.key.fix_all"))] if run and view.fixable() else []),
             *([] if wide or not run else [key("Tab", t("issues.key.list"))]),
             key(t("screen.key.ctrl_c"), t("issues.key.leave"))]
    while len(parts) > 1 and terminal._width("    ".join(parts)) > width:
        parts.pop(0)
    left = "    ".join(parts)
    command = terminal.paint(migrations.continue_command(view.m.folder), "grey")
    if terminal._width(left) + terminal._width(command) + 2 <= width:
        return [_lr(left, command, width)]
    return [terminal._cut(left, width), terminal._cut(command, width)]


def _card(view: View, width: int) -> list[str]:
    """The screen's own cards, as the live screen frames a wait's: plan all, stop planning all, leaving, another
    test account."""
    P = terminal.paint
    card = view.card
    assert card is not None
    inner = max(min(width - 10, 80), 20)
    kind = card["kind"]

    def wrap(text: str, colour: terminal.Colour | None = None) -> list[str]:
        return live._paint_rows(terminal.wrap(text, inner), colour)

    if kind in ("plan_all", "stop_all", "fix_all"):
        body = [P("? " + t(f"issues.card.{kind}", n=card["n"]), "yellow"), "",
                *wrap(t(f"issues.card.{kind}.what", n=card["n"]), "bold"), *wrap(t(f"issues.card.{kind}.more")), "",
                _number(1, t(f"issues.card.{kind}.yes", n=card["n"])), _number(2, t(f"issues.card.{kind}.no")), "",
                P(t("issues.card.keys"), "grey")]
    elif kind == "leave":
        body = [P("? " + t("issues.card.leave"), "yellow"), "",
                *wrap(t("issues.card.leave.what", name=_safe(card["name"])), "bold"), *wrap(t("issues.card.leave.more")), "",
                _number(1, t("issues.card.leave.wait")), _number(2, t("issues.card.leave.stop")),
                _number(3, t("issues.card.leave.stay")), "", P(t("issues.card.leave.keys"), "grey")]
    else:
        blink = "\x1b[7m \x1b[0m" if terminal._coloured() and int(time.time() * 2) % 2 == 0 else " "
        on = card["field"]
        replaces = card.get("replaces")
        body = [P("? " + t("issues.card.account"), "yellow"), "", *wrap(t("issues.card.account.what"), "grey"), "",
                *([] if replaces is None else [*wrap(t("issues.card.account.replaces", label=_safe(replaces))
                                                     if replaces else t("issues.card.account.replaces_one"), "bold"), ""]),
                P(terminal.pad(t("start.account_user_done"), 12), "grey") + P("› ", "cyan" if on == 0 else "grey")
                + _safe(card["user"]) + (blink if on == 0 else ""),
                P(terminal.pad(t("start.account_password_done"), 12), "grey") + P("› ", "cyan" if on == 1 else "grey")
                + "•" * len(card["password"]) + (blink if on == 1 else ""),
                *([""] + wrap(card["why"], "red") if card.get("why") else []), "",
                P(t("issues.card.account.keys"), "grey")]
    edge = P("┃", "yellow")
    return [P("┏" + "━" * (inner + 6) + "┓", "yellow"),
            *(f"{edge}   {terminal.pad(terminal._cut(row, inner), inner)}   {edge}" for row in ["", *body, ""]),
            P("┗" + "━" * (inner + 6) + "┛", "yellow")]


def _over(lines: list[str], card: list[str], width: int) -> list[str]:
    """`lines` greyed with `card` over their middle."""
    plain = [terminal.SGR.sub("", line) for line in lines]
    top = max((len(lines) - len(card)) // 2, 0)
    x = max((width - terminal._width(card[0])) // 2, 0)
    out = []
    for i, line in enumerate(plain):
        if top <= i < top + len(card):
            c = card[i - top]
            out.append(terminal.paint(live._cells(line, 0, x), "grey") + c
                       + terminal.paint(live._cells(line, x + terminal._width(c), width).rstrip(), "grey"))
        else:
            out.append(terminal.paint(line, "grey") if line.strip() else "")
    return out


def _finishing(view: View, width: int) -> list[str]:
    """Finishing up: what harmonify does before the window closes, each part marked as the run's own steps say."""
    P = terminal.paint
    state, w = view.state, min(width, 100)
    parts = [t("issues.finish.build"), t("issues.finish.install"), t("issues.finish.check"), t("issues.finish.report")]
    # harmonify's own steps: the build, the install, then the code check until the final step is done
    final = state.steps["final"].status
    at = {"final_build": 0, "final_install": 1}.get(state.activity.now, 2) if final == "now" else 3 if final == "done" else 0
    out = [*_head(view, width), P(t("issues.finish.title"), "bold"), "", *live._paint_rows(
        terminal.wrap(t("issues.finish.what"), w), "grey"), ""]
    for k, text in enumerate(parts):
        mark = P("✓", "green") if k < at else P("●", "cyan") if k == at else P("○", "grey")
        out.append(f"{mark} " + (P(text, "bold") if k == at else P(text, "grey")))
    return [*out, "", P(t("screen.key.ctrl_c"), "bold") + " " + P(t("issues.finish.leave"), "grey")]


def frame(view: View, width: int, height: int, notice: str | None, asking: bool = False) -> list[str]:
    """The screen in `height` lines of at most `width` columns."""
    state, P = view.state, terminal.paint
    if asking:  # a question asked under the screen: its top alone
        return [terminal._cut(x, width) for x in _head(view, width)][:height]
    if view.finishing or (view.steps is not None and view.steps.leaving.is_set() and view.steps.current is None):
        view.finishing = True
        urgent = blocks.marked("!", notice, width) if notice else []
        lines = [terminal._cut(x, width) for x in [*_finishing(view, width), "", *urgent]][:height]
        if (p := state.pause) is not None:  # the final build's or install's wait (a phone gone, signing): its card
            lines = [terminal._cut(x, width)
                     for x in live._carded(state, p, [*lines, *([""] * (height - len(lines)))], width, 1)]
        return lines[:height]
    head = _head(view, width)
    wide = width >= live.WIDE
    p = state.pause
    foot: list[str] = [row for text in state.notices[-3:] for row in blocks.marked("!", _safe(text), width)]
    if view.note:
        foot += blocks.marked("!", view.note, width)
    if notice:
        foot += blocks.marked("!", notice, width)
    if p is not None and view.hidden_pause == p.cause:
        cause = pause.cause_text(p.cause, p.params)
        foot.append(P(terminal._cut("‖ " + _safe(cause[:1].upper() + cause[1:]) + ". " + t("issues.pause_line"), width),
                      "yellow"))
    elif p is None:
        view.hidden_pause = ""
    if view.steps is not None and view.steps.leaving.is_set():
        foot.append(P("! " + t("issues.leaving_after"), "yellow"))
    # harmonify's own work before a step (the original app built and installed again): said, as the AI's is
    now = state.activity.now
    if view.steps is not None and view.steps.current is None and p is None and state.activity.busy() \
            and messages.has(f"now.{now}"):
        foot.append(P("●", "cyan") + " " + P(terminal._cut(_safe(t(f"now.{now}", device=state.simulator,
                                                                    xcode=state.xcode)), width - 2), "grey"))
    foot += live._status(state, width)  # what the AI session of a step does
    if view.running() and height >= 30:
        one = state.source in ("", "emulator", "simulator")
        foot += [P(terminal._cut(t(f"screen.footer.keep{'_awake' if state.awake else ''}{'_one' if one else ''}"), width),
                   "grey")]
    foot += _keys(view, width, wide)
    rows = max(height - len(head) - len(foot) - 1, 3)
    if state.page != "run":
        page = live._scrolled(state, live._time_page(state, width) if state.page == "time" else
                              live._tokens_page(state, width), rows)
    else:
        entry = view.chosen()
        main_w = width - LIST - 3 if wide else width
        box = _box(view, entry, main_w)
        view.drawn = (view.at, view.options(entry) if wide or view.wide_thread else [])
        story = view.thread(entry, main_w)
        room = max(rows - len(box) - 1, 1)
        view.back = max(0, min(view.back, len(story) - room))
        end = len(story) - view.back
        shown = story[max(end - room, 0):end] if len(story) > room else story + [""] * (room - len(story))
        if len(story) > room and end - room > 0:
            shown[0] = P("↑ " + t("screen.more", n=end - room) + " · PgUp", "grey")
        if view.back:
            shown[-1] = P("↓ " + t("screen.more", n=view.back) + " · PgDn", "grey")
        main = [*shown, "", *box]
        side = _side(view, LIST if wide else width, rows) if wide or not view.wide_thread else []
        if wide:
            side += [""] * (rows - len(side))
            main += [""] * (rows - len(main))
            page = [terminal.pad(terminal._cut(a, LIST), LIST) + P(" │ ", "grey") + b for a, b in zip(side, main)]
        else:
            page = main if view.wide_thread else side
    page = [*page, *([""] * (rows - len(page)))][:rows]
    lines = [terminal._cut(x, width) for x in [*head, *page, "", *foot]]
    if view.card is not None:
        lines = _over(lines, _card(view, width), width)
    elif p is not None and view.hidden_pause != p.cause:
        lines = [terminal._cut(x, width) for x in live._carded(state, p, lines, width, len(_keys(view, width, wide)))]
    return lines[:height]


def _side(view: View, width: int, rows: int) -> list[str]:
    """The list in `rows` lines; a long one moves only when the chosen row would leave the window."""
    entries = view.entries(width)
    at = next((e.key for e in entries if e.key == view.at), next(e.key for e in entries if e.key))
    out = [_reverse(e.line, width) if e.key == at else e.line for e in entries]
    chosen = next(k for k, e in enumerate(entries) if e.key == at)
    if len(out) <= rows:
        view.top = 0
        return out
    view.top = min(view.top, chosen - 1) if chosen <= view.top else \
        max(view.top, chosen - rows + 3) if chosen >= view.top + rows - 2 else view.top
    start = view.top = max(0, min(view.top, len(out) - rows + 1))
    more = sum(1 for e in entries[start + rows - 1:] if e.key)
    out = [*out[start:start + rows - 1], terminal.paint("   ↓ " + t("screen.more", n=more), "grey")] if more else \
        out[start:start + rows]
    if start:
        out[0] = terminal.paint("   ↑ " + t("issues.more_above"), "grey")
    return out


def note_build(m: Migration) -> None:
    """A migration whose newest final build failed gets "The app does not build" as an issue, once, which every other
    issue waits for; one whose newest final install was refused for what its project says gets that as an issue."""
    runs = records.read(m)
    builds = [r for r in runs if r.get("type") == "final-build"]
    recs = issues.read(m)
    about = {r.get("id") for r in recs if r.get("type") == "issue" and r.get("build") is True}
    # a fix of it that built since that final build: the build is repaired, whether or not a final build ran after
    # it (the customer stopped before leaving)
    fixes = [fix for key in about if (fix := issues.built([r for r in recs if r.get("issue") == key])) is not None]
    repaired = builds and any(records.seconds(r.get("t")) >= records.seconds(builds[-1].get("t")) for r in fixes)
    if builds and builds[-1].get("ok") is False and not repaired:
        try:
            issues.build_failed(m, t("issues.build_name"))
        except OSError:
            pass
    if why := finish.refusal(m):
        at = next(r.get("t") for r in reversed(runs) if r.get("type") == "final-install")
        try:
            issues.install_refused(m, t("issues.install_refused", why=why), why, records.seconds(at))
        except OSError:
            pass


def browse(m: Migration, app: str, resumed: bool = False) -> View | None:
    """The list opened from the migration's files alone, under its run lock: no phone, no AI, nothing changed. Returns
    the view once the customer asks for AI work (the run then starts under it), None when they leave. `resumed`:
    work was left open by a stop, so the run goes straight on."""
    from harmonify.ai import backend as ai_backend
    from harmonify.migration import agent_loop, layout
    from harmonify.terminal import screen

    note_build(m)
    state = State(m, app)
    state.activity.backend = ai_backend.of(layout.open(m.folder)[1])
    state.recount()
    view = View(m, state)
    _, found = view.load()
    if resumed or issues.jobs(found):  # asked before, and never started
        return view
    import signal

    before = signal.getsignal(signal.SIGINT)
    agent_loop._handle(agent_loop._stop_on_signal)
    try:
        with agent_loop.migration_lock(m), \
                screen.Live(lambda width, height, notice: frame(view, width, height, notice), t("issues.ctrl_c"),
                            view.key, more_keys=True) as state.live:
            while not view.wants_run.wait(0.2):
                pass
    except agent_loop.Stopped:
        return None
    finally:
        signal.signal(signal.SIGINT, before)
    return view


def this_time(m: Migration, since: float) -> str:
    """The end screen's line for a sitting: what it settled, the plans that wait and what is still open."""
    found = issues.issues(features.load(m.data), issues.read(m))
    recent = [i for i in found if any(records.seconds(r.get("t")) >= int(since) for r in i.thread)]
    return t("issues.end.this_time", settled=sum(i.state == "settled" for i in recent),
             plans=sum(i.state == "plan" for i in found), open=sum(i.state in ("open", "queued") for i in found))
