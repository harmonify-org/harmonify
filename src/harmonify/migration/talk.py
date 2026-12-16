"""What the customer says to a run while it works. A message is a synced record first (messages.jsonl: nothing typed
is lost to a stop), then written to the AI's open session (`Line`), and kept in work/CUSTOMER.md for later rounds.
That the AI got it is the AI tool's own word (its backend's `Talk`), never the AI's: until then it waits, through a
round's end, a pause or a stop, for the next session that takes messages."""

from __future__ import annotations

import contextlib
import queue
import threading
import time
import uuid
from dataclasses import dataclass, replace
from typing import IO

from harmonify import masking
from harmonify.ai.backend import Talk
from harmonify.migration import log, records
from harmonify.migration.layout import Migration
from harmonify.system import files

FILE = "messages.jsonl"
NOTES = "CUSTOMER.md"  # in work/: what the AI was told in the rounds before
MAX = 4000  # characters of one message
STEP = 1.0  # seconds between two looks for a new message
UNREAD = 30.0  # seconds a session whose turn is over is kept open for a message its tool took but never gave the AI
LOG = log.logger("talk")
# what the AI reads around the customer's words
SAID = ("Message from the customer, who is watching this run:\n\n{text}\n\nFollow it from your next step on: it "
        "comes before GOAL.md where it says how the app should look or behave, or what to work on first. It changes "
        "nothing about how you check and report: every feature still gets its honest result. harmonify keeps it in "
        f"{NOTES} for the rounds after this one.")
HEAD = ("# What the customer asked for during this run\n\nOldest first. Each comes before GOAL.md where it says how "
        "the app should look or behave, or what to work on first. None changes how you check and report: every "
        "feature still gets its honest result.\n\n")
NOTE = f"Then read {NOTES}: what the customer asked for during this run."
WAITS = "the customer wrote to you during this run and you have not been given it yet: it comes with your next round"


@dataclass(frozen=True)
class Message:
    key: str
    text: str
    at: float
    later: bool = False  # for when the AI's turn ends, not while it works
    read: float | None = None  # when the AI got it
    round: int = 0  # the round it got it in
    given: bool = False  # it came with that round's start, in the file its prompt names: no AI tool's word for it
    issue: str = ""  # the interactive fix's issue it was said in, for the step in progress on it


def say(m: Migration, text: str, later: bool = False, issue: str = "") -> str:
    """The customer's message, on disk before it returns its id. OSError when it couldn't be written: nothing may
    show as said that isn't kept."""
    key = str(uuid.uuid4())
    if not records.append_to(m, FILE, "said", sync=True, key=key, text=text[:MAX], **({"later": True} if later else {}),
                             **({"issue": issue} if issue else {})):
        raise OSError("the message couldn't be written")
    return key


def drop(m: Migration, key: str) -> None:
    """A message no session will get as it is: its issue's step ended first, and it became that issue's next step."""
    records.append_to(m, FILE, "dropped", sync=True, key=key)


def messages(m: Migration) -> list[Message]:
    """Every message, oldest first, each with whether the AI got it."""
    found: dict[str, Message] = {}
    for r in records.read(m, FILE):
        key = str(r.get("key") or "")
        if r.get("type") == "said" and key:
            found[key] = Message(key, str(r.get("text") or ""), records.seconds(r.get("t")), r.get("later") is True,
                                 issue=str(r.get("issue") or ""))
        elif r.get("type") in ("read", "given") and key in found and found[key].read is None:
            n = r.get("round")
            found[key] = replace(found[key], read=records.seconds(r.get("t")), round=n if isinstance(n, int) else 0,
                                 given=r["type"] == "given")
        elif r.get("type") == "dropped":
            found.pop(key, None)
    return list(found.values())


def waiting(m: Migration) -> list[Message]:
    """The run's own messages no AI got yet (an issue's go to its step's session, or become its next step)."""
    return [x for x in messages(m) if x.read is None and not x.issue]


def blocker(m: Migration) -> str:
    """Why a run can't finish yet: something the customer wrote still waits for a round to give it to the AI."""
    return WAITS if waiting(m) else ""


def given(m: Migration, n: int, these: list[Message]) -> None:
    """Round `n` started with `these` in the file its prompt names (`note`): its session takes no message while it
    works, or none of the run's own. Written once the session runs, and never called read: no AI tool said so."""
    for x in these:
        records.append_to(m, FILE, "given", sync=True, key=x.key, round=n)


def note(m: Migration, also: list[Message] | tuple[()] = ()) -> str:
    """Before a round: work/CUSTOMER.md holds what the AI got in the rounds before and what comes with this one
    (`also`), through the run's mask as everything given to the AI, and the sentence for the round's prompt that
    names it; "" and no file while there is none, so a run nobody talks to starts each round with the words it
    always had."""
    told = [*(x for x in messages(m) if x.read is not None and not x.issue), *also]  # an issue's own: its ISSUE.md
    if not told:
        files.unlink_beneath(m.work, NOTES)
        return ""
    text = HEAD + "".join(f"- {' '.join(x.text.split())}\n" for x in told)
    files.replace_beneath(m.work, NOTES, masking.active().text(text).encode("utf-8"), 0o644)
    return NOTE


class Line:
    """One open session's input in round `n`: waiting messages are written as they come, the AI tool's word that
    the AI got one is recorded, and the input closes once the AI's turn ended with nothing more to say. Every write
    is a thread of its own, so a tool that stopped reading holds up neither the stream's reader nor the round's wait
    (its hang guard, a lost phone, a stop)."""

    def __init__(self, m: Migration, n: int, talk: Talk, pipe: IO[bytes], issue: str = ""):
        self.m, self.n, self.talk, self.pipe, self.issue = m, n, talk, pipe, issue  # `issue`: only what was said in it
        self.sent: set[str] = set()
        self.recorded = 0  # how many of talk.read are on disk
        self.replies: queue.Queue[bytes] = queue.Queue()  # what the tool waits for after a line of its own
        self.closed = threading.Event()
        self.lock = threading.Lock()  # one look for new messages at a time
        self.unread_since: float | None = None

    def start(self) -> None:
        """Once the stream's reader runs: what opens the session, then the messages as they come."""
        threading.Thread(target=self._run, daemon=True, name=f"session{self.n}-input").start()

    def _run(self) -> None:
        try:
            self._write(self.talk.start())
            while not self.closed.is_set():
                with contextlib.suppress(queue.Empty):
                    if not self._write(self.replies.get(timeout=STEP)):
                        return
                try:
                    self.tick()
                except Exception as e:  # a message that can't be given waits; the session goes on
                    LOG.warning(f"round {self.n}: a message from the customer couldn't be given to the AI: {e!r}")
        finally:
            with contextlib.suppress(OSError, ValueError):
                self.pipe.close()

    def _write(self, data: bytes) -> bool:
        """False when the session is gone (it ended or was stopped), or the round's wait is over: nothing more is
        written, and what wasn't read waits for the next one."""
        if self.closed.is_set():
            return False
        try:
            self.pipe.write(data)
            self.pipe.flush()
        except (OSError, ValueError):
            self.closed.set()
            return False
        return True

    def hear(self, line: bytes) -> bytes:
        """A line of the session's stream; returns it as every other reader gets it (b"": none of theirs), whatever
        becomes of its own reading of it."""
        text = line.decode("utf-8", "replace")
        try:
            self._heard(text)
        except Exception as e:
            LOG.warning(f"round {self.n}: a line of the session couldn't be read for the customer's messages: {e!r}")
        shaped = self.talk.shape(text)
        return line if shaped is text else shaped.encode("utf-8")

    def _heard(self, text: str) -> None:
        if reply := self.talk.hear(text):
            self.replies.put(reply)
        while self.talk.refused:
            self.sent.discard(self.talk.refused.pop())
        for key in self.talk.read[self.recorded:]:
            self.recorded += 1
            if key in self.sent:
                records.append_to(self.m, FILE, "read", sync=True, key=key, round=self.n)

    def tick(self) -> None:
        with self.lock:
            if not self.closed.is_set():
                self._tick()

    def _tick(self) -> None:
        idle = self.talk.idle  # read before the messages: one said after it still finds the input open
        for x in messages(self.m):
            if x.read is not None or x.key in self.sent or x.issue != self.issue or (x.later and not idle):
                continue
            data = self.talk.say(x.key, SAID.format(text=masking.active().text(x.text)))
            if data is None:
                break  # in order: the ones after it wait with it
            self.sent.add(x.key)  # before it is written: the tool's word for it may come at once
            if not self._write(data):
                self.sent.discard(x.key)
                break
            LOG.info(f"round {self.n}: a message from the customer given to the AI tool")
        if not (idle and self.talk.idle):
            self.unread_since = None
            return
        # the turn is over. A message the tool took but hasn't given the AI holds the session open, for a while:
        # the tool still owes the AI its words; one it never gives waits for the next round
        if self.sent - set(self.talk.read) and not self.talk.over:
            self.unread_since = self.unread_since or time.monotonic()
            if time.monotonic() - self.unread_since < UNREAD:
                return
        self.closed.set()

    def close(self) -> None:
        """The round's wait is over: nothing more is written, and the input closes (a write a stopped tool holds up
        ends with the tool)."""
        self.closed.set()
