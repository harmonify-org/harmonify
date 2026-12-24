"""A Codex session that stays open to the customer's messages: `codex app-server`, whose `turn/steer` gives the AI a
message at its next step (`codex exec` takes none). `as_exec` reads its lines as exec's events, so a round's stream
keeps one shape. The app-server can't leave out the customer's settings file and rules as exec does, and a rule there
runs a command outside the sandbox, so it runs in harmonify's own Codex folder (`home`) with only their sign-in."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from harmonify import config
from harmonify.ai.backend import Talk
from harmonify.system import files

FOLDER = "codex-sessions"  # in the settings folder
# the customer's sign-in and the lock Codex holds while it renews it: shared, so neither side signs the other out
# (Codex follows a linked auth.json and replaces what it names, codex-rs/login/src/auth/storage_file.rs)
SHARED = ("auth.json", "auth.lock")
# what a stream needs none of: each character the AI writes, a command's output as it comes
QUIET = ["item/agentMessage/delta", "item/reasoning/textDelta", "item/reasoning/summaryTextDelta",
         "item/reasoning/summaryPartAdded", "item/commandExecution/outputDelta", "item/fileChange/outputDelta",
         "item/fileChange/patchUpdated", "item/plan/delta", "turn/diff/updated", "thread/status/changed"]
ITEMS = {"commandExecution": "command_execution", "fileChange": "file_change", "mcpToolCall": "mcp_tool_call",
         "webSearch": "web_search", "agentMessage": "agent_message", "reasoning": "reasoning",
         "contextCompaction": "context_compaction"}
KEYS = {"aggregatedOutput": "aggregated_output", "exitCode": "exit_code"}
TOKENS = {"inputTokens": "input_tokens", "cachedInputTokens": "cached_input_tokens",
          "cacheWriteInputTokens": "cache_write_input_tokens", "outputTokens": "output_tokens"}
START, THREAD, TURN = 1, 2, 3  # the ids of the three requests that open a session


def home(own: Path) -> Path | None:
    """harmonify's Codex folder for a session of the customer whose Codex folder is `own`; None when their sign-in
    can't be linked into it (no sign-in file there, no right to make a link, or a link Windows made and won't
    follow), or when `own` is that very folder: nothing in it is the customer's to replace."""
    if not (own / SHARED[0]).is_file() or os.path.realpath(own) == os.path.realpath(config.config_dir() / FOLDER):
        return None
    folder = config.private_dir(config.config_dir() / FOLDER, own=True, refuse_link=True)
    try:
        for name in SHARED:
            link = folder / name
            if not os.path.islink(link) or os.readlink(link) != str(own / name):
                if os.path.lexists(link):
                    files.remove_tree(folder, name)
                os.symlink(own / name, link)
    except OSError:
        return None
    return folder if (folder / SHARED[0]).is_file() else None


def _line(method: str, params: dict | None = None, id: int | None = None) -> bytes:
    said = {"method": method, **({} if id is None else {"id": id}), **({} if params is None else {"params": params})}
    return (json.dumps(said) + "\n").encode()


def _text(text: str) -> list[dict]:
    return [{"type": "text", "text": text}]


def _d(v: object) -> dict:
    return v if isinstance(v, dict) else {}


class Server(Talk):
    """The requests of one session: initialize, a thread in `cwd` on `model` (its sandbox, approvals and the rest
    come from the command's own settings, as exec's), a turn with the round's prompt; then each message steers the
    turn in progress, or starts the next when none is. A steer the turn's end beat is refused by Codex and said
    again."""

    def __init__(self, prompt: str, model: str, cwd: str, version: str) -> None:
        super().__init__()
        self.prompt, self.model, self.cwd, self.version = prompt, model, cwd, version
        self.thread = self.turn = ""
        self.ids = TURN
        self.asked: dict[int, tuple[str, bool]] = {}  # a message's request (its id, as a steer), until answered
        self.ready = False  # Codex took the round's own turn: only then a message, which never goes before it
        self.lock = threading.Lock()  # what a line says and what is said next never mix: one at a time
        self.usage: dict[str, int] = {}  # the session's token counts as they come
        self.counted: dict[str, int] = {}  # and as they were at the last turn's end

    def start(self) -> bytes:
        return _line("initialize", {"clientInfo": {"name": "harmonify", "title": "harmonify", "version": self.version},
                                    "capabilities": {"optOutNotificationMethods": QUIET}}, START)

    def say(self, key: str, text: str) -> bytes | None:
        with self.lock:
            if not self.ready or self.over:
                return None
            self.ids += 1
            self.asked[self.ids] = key, bool(self.turn)
            said = {"threadId": self.thread, "clientUserMessageId": key, "input": _text(text)}
            if self.turn:
                return _line("turn/steer", said | {"expectedTurnId": self.turn}, self.ids)
            self.idle = False
            return _line("turn/start", said, self.ids)

    def hear(self, line: str) -> bytes:
        try:
            ev = json.loads(line)
        except (ValueError, RecursionError):
            return b""
        if not isinstance(ev, dict):
            return b""
        with self.lock:
            return self._hear(ev)

    def _hear(self, ev: dict) -> bytes:
        method, params, n = ev.get("method"), _d(ev.get("params")), ev.get("id")
        if method is None:  # an answer to one of harmonify's requests
            failed = not isinstance(ev.get("result"), dict)
            key, steer = self.asked.pop(n, ("", False))  # type: ignore[arg-type]
            if key and failed and steer:  # the turn's end beat it: said again, as a turn of its own
                self.refused.append(key)
            elif key and failed:  # Codex starts no turn for it: the session takes no more, it waits for the next
                self.idle = self.over = True
            elif failed and n in (START, THREAD, TURN):  # the session can't start: it ends
                self.idle = self.over = True
            elif n == START:
                return _line("initialized") + _line("thread/start", {"model": self.model, "cwd": self.cwd}, THREAD)
            elif n == THREAD:
                self.thread = str(_d(ev["result"].get("thread")).get("id") or "")
                return _line("turn/start", {"threadId": self.thread, "input": _text(self.prompt)}, TURN)
            elif n == TURN:
                self.ready = True
            return b""
        if n is not None:  # Codex asks harmonify something (an approval): the round's settings allow none
            return (json.dumps({"id": n, "error": {"code": -32601, "message": "not answered"}}) + "\n").encode()
        turn, item = _d(params.get("turn")), _d(params.get("item"))
        if method == "turn/started":
            self.turn, self.idle = str(turn.get("id") or ""), False
        elif method == "turn/completed":  # one that failed ends the session: its end is the round's
            self.turn, self.idle, self.over = "", True, self.over or turn.get("status") != "completed"
        elif method == "item/started" and item.get("type") == "userMessage" and item.get("clientId"):
            self.read.append(str(item["clientId"]))
        return b""


    def shape(self, line: str) -> str:
        try:
            ev = json.loads(line)
        except (ValueError, RecursionError):
            return line
        if not isinstance(ev, dict):  # Codex's own stderr
            return line
        said = as_exec(ev, self.usage)
        if said.get("type") == "turn.completed":  # the session's counts so far: this turn's own, as exec says them
            said["usage"] = {k: v - self.counted.get(k, 0) for k, v in self.usage.items()}
            self.counted = dict(self.usage)
        return json.dumps(said) + "\n" if said else ""


def as_exec(ev: dict, usage: dict) -> dict:
    """An app-server line as the `exec --json` event that says the same ({}: none does). `usage` keeps the session's
    token counts as they come, for the turn's end."""
    method, params = ev.get("method"), _d(ev.get("params"))
    if method is None:
        thread = _d(_d(ev.get("result")).get("thread"))
        if ev.get("id") == THREAD and thread:
            return {"type": "thread.started", "thread_id": thread.get("id")}
        if ev.get("id") in (START, THREAD, TURN) and isinstance(ev.get("error"), dict):  # the session never started
            return {"type": "turn.failed", "error": {"message": ev["error"].get("message")}}
        return {}
    item = _d(params.get("item"))
    if method == "turn/started":  # exec says it too: a stream that ends here is of a turn in progress
        return {"type": "turn.started"}
    if method in ("item/started", "item/completed") and item.get("type") in ITEMS:
        status = item.get("status")
        return {"type": method.replace("/", "."), "item": {
            **{KEYS.get(k, k): v for k, v in item.items()}, "type": ITEMS[item["type"]],
            "status": "in_progress" if status == "inProgress" else status}}
    if method == "thread/tokenUsage/updated":
        total = _d(_d(params.get("tokenUsage")).get("total"))
        usage.update({TOKENS[k]: v for k, v in total.items() if k in TOKENS})
    elif method == "turn/completed":
        turn = _d(params.get("turn"))
        if turn.get("status") == "completed":
            return {"type": "turn.completed", "usage": dict(usage)}
        return {"type": "turn.failed", "error": {"message": _d(turn.get("error")).get("message") or turn.get("status")}}
    elif method == "error":  # a retry's error comes apart from its notice: one line, as `codex exec` prints it
        error = _d(params.get("error"))
        details = error.get("additionalDetails") if params.get("willRetry") else None
        return {"type": "error", "message": f"{error.get('message')} ({details})" if details else error.get("message")}
    elif method in ("warning", "configWarning"):  # exec says these as an error item
        return {"type": "item.completed", "item": {"type": "error", "message": params.get("message") or params.get("summary")}}
    return {}
