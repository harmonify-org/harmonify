"""A private transport to Codex's separate executor, never a local tool implementation.

`exec --ignore-user-config` skips environments.toml too, so CODEX_EXEC_SERVER_URL selects a remote-only environment
while the Medium host keeps its real auth home. That transport has no bearer-token option: this bridge accepts one
connection by a random URL path, then relays JSON RPC to the Low executor's inherited pipes. Commands get no listener
or credential; losing either end ends the round, never falling back to a local executor.
"""

from __future__ import annotations

import contextlib
import json
import logging
import secrets
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

from websockets.exceptions import ConnectionClosed
from websockets.sync.server import ServerConnection, serve

URL_VAR = "CODEX_EXEC_SERVER_URL"
MAX_MESSAGE = 64 * 1024 * 1024  # Codex's stdio JSON RPC ceiling.
REFUSED = 126


class Bridge:
    """One trusted host connection to one executor process. Owns both lifetimes, with no recovery route."""

    def __init__(self, argv: list[str], env: dict[str, str], cwd: Path):
        self.argv, self.env, self.cwd = argv, env, cwd
        self.failed = threading.Event()
        self.closed = threading.Event()
        self.connected = threading.Event()
        self.initialized = threading.Event()
        self.completed = threading.Event()
        self.executor_died = threading.Event()
        self.transport_broke = threading.Event()
        self._initialize_id = None
        self._claimed = False
        self._claim_lock = threading.Lock()
        self._path = "/" + secrets.token_hex(32)
        self.process: subprocess.Popen | None = None
        self.connection: ServerConnection | None = None
        self._threads: list[threading.Thread] = []
        self.methods: set[str] = set()
        self.stderr = bytearray()

    def _authenticate(self, connection, request):
        # Origin is never set by Codex. Refuse browser callers even if a URL leaks into browser history.
        with self._claim_lock:
            if ("Origin" in request.headers or not secrets.compare_digest(request.path, self._path)
                    or self._claimed or self.closed.is_set() or self.failed.is_set()):
                return connection.respond(403, "refused")
            self._claimed = True

    def _thread(self, target: Callable[[], None]) -> None:
        thread = threading.Thread(target=target, daemon=True)
        self._threads.append(thread)
        thread.start()

    def __enter__(self):
        try:
            self.process = subprocess.Popen(self.argv, cwd=self.cwd, env=self.env, stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            # The URL is a credential: never let a transport exception log it (including handshake errors).
            logger = logging.Logger(__name__, level=logging.CRITICAL + 1)
            self.listener = serve(self._relay, "127.0.0.1", 0, process_request=self._authenticate,
                                  max_size=MAX_MESSAGE, compression=None, logger=logger)
            self.url = f"ws://127.0.0.1:{self.listener.socket.getsockname()[1]}{self._path}"
            self._thread(self.listener.serve_forever)
            self._thread(self._watch_executor)
            self._thread(self._read_error)
            return self
        except BaseException:
            self.close()
            raise

    def _watch_executor(self) -> None:
        self.process.wait()
        if not self.closed.is_set():
            self.executor_died.set()
            self.failed.set()
        if self.connection is not None:
            self.connection.close()

    def _read_error(self) -> None:
        try:
            while chunk := self.process.stderr.read1(4096):
                self.stderr.extend(chunk)
                del self.stderr[:-32768]
        except OSError:
            pass

    def detail(self) -> str:
        """A bounded executor diagnostic. The executor never has a bridge URL or provider credential."""
        return " ".join(bytes(self.stderr).decode("utf-8", "replace").split())[-400:]

    @staticmethod
    def _message(data: str | bytes) -> bytes:
        if isinstance(data, bytes):
            data = data.decode("utf-8")
        if not isinstance(json.loads(data), dict):
            raise ValueError("executor message is not an object")
        # Stdio has one object per line, even if a WebSocket peer pretty-prints its JSON.
        return json.dumps(json.loads(data), separators=(",", ":")).encode("utf-8")

    def _relay(self, connection: ServerConnection) -> None:
        self.connection = connection
        self.connected.set()

        def output() -> None:
            try:
                while not self.closed.is_set():
                    line = self.process.stdout.readline(MAX_MESSAGE + 1)
                    if not line or len(line) > MAX_MESSAGE:
                        break
                    data = self._message(line).decode("utf-8")
                    response = json.loads(data)
                    if response.get("id") == self._initialize_id and isinstance(response.get("result"), dict) \
                            and response["result"].get("sessionId"):
                        self.initialized.set()
                    connection.send(data)
            except (OSError, ValueError, ConnectionClosed):
                pass
            finally:
                if not self.closed.is_set():
                    self.transport_broke.set()
                    self.failed.set()
                connection.close()

        self._thread(output)
        try:
            for data in connection:
                message = self._message(data)
                request = json.loads(message)
                if isinstance(request.get("method"), str):
                    self.methods.add(request["method"])
                if request.get("method") == "initialize":
                    self._initialize_id = request.get("id")
                self.process.stdin.write(message + b"\n")
                self.process.stdin.flush()
        except ValueError:
            self.transport_broke.set()
        except (OSError, ConnectionClosed):
            pass
        finally:
            if not self.closed.is_set():
                self.failed.set()

    def supervise(self, argv: list[str], env: dict[str, str], timeout: float = 30, *,
                  output: Callable[[bytes], None] | None = None, run_timeout: float | None = None) -> int:
        """Run the Medium host; a failed executor or missing startup handshake kills its owning starter/job."""
        import time

        deadline = time.monotonic() + timeout
        end = time.monotonic() + run_timeout if run_timeout is not None else None
        # The host has auth and its real home. The executor has only its own explicit environment.
        complete = self.completed

        def read_output():
            try:
                for line in host.stdout:
                    # Preserve exec's ordinary stream, including partial/failure events. Only a genuine completed
                    # turn permits an orderly connection close just before the host's process exits.
                    with contextlib.suppress(ValueError, UnicodeError):
                        if json.loads(line).get("type") == "turn.completed":
                            complete.set()
                    if output is None:
                        sys.stdout.buffer.write(line)
                        sys.stdout.buffer.flush()
                    else:
                        output(line)
            except (OSError, ValueError):
                self.failed.set()

        def broken() -> bool:
            return self.executor_died.is_set() or self.transport_broke.is_set() or self.process.poll() is not None

        with subprocess.Popen(argv, cwd=self.cwd, env=env | {URL_VAR: self.url}, stdout=subprocess.PIPE) as host:
            reader = threading.Thread(target=read_output, daemon=True)
            reader.start()
            try:
                while True:
                    code = host.poll()
                    if code is not None:
                        reader.join(5)
                        return REFUSED if code == 0 and (broken() or not self.initialized.is_set()
                                                        or not complete.is_set()) else code
                    if self.failed.is_set() or (not self.initialized.is_set() and time.monotonic() >= deadline) \
                            or (end is not None and time.monotonic() >= end):
                        # Codex drops its WebSocket without a close frame on ordinary exit. Let stdout's already
                        # written final event drain; server death or invalid RPC never gets this allowance.
                        if self.failed.is_set() and not broken():
                            complete.wait(.1)
                        if complete.is_set() and self.initialized.is_set() and not broken():
                            with contextlib.suppress(subprocess.TimeoutExpired):
                                # Codex uploads its metrics after the drop, for up to its 10-second export timeout.
                                # Its exit then gets the same verdict as above, so an executor that died meanwhile
                                # still refuses the round.
                                host.wait(timeout=15)
                                continue
                        host.terminate()
                        host.wait(timeout=5)
                        return REFUSED
                    self.failed.wait(.05)
            finally:
                if host.poll() is None:
                    host.kill()
                    host.wait()
                reader.join(5)
                host.stdout.close()

    def close(self) -> None:
        self.closed.set()
        if hasattr(self, "listener"):
            self.listener.shutdown()
        if self.connection is not None:
            self.connection.close()
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
                with contextlib.suppress(OSError):
                    pipe.close()
        for thread in self._threads:
            if thread is not threading.current_thread():
                thread.join(timeout=5)

    def __exit__(self, *args):
        self.close()
