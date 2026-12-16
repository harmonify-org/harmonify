"""The download child, so a stuck download (urlopen's timeout leaves out the DNS lookup) is killed with everything it
holds:

Each form reads the address as the first line of its stdin, never from its command line (any user's process list
shows that, and a mirror's address may hold a token).

  python -I -m harmonify.toolchain.fetch <part> <size> <algo>:<hex> <stall seconds>
      streams the address into <part> (a new file), hashed while written and fsynced; renamed to <part> without `.part`
      only when its size and checksum match (`none:` for a file its publisher gives no checksum of: the size only).
      Prints the bytes received so far, one number per line, whenever some arrived (at most every 0.25 s). Exit 0:
      done; 2: size or checksum mismatch (the part is deleted); 75: no data for <stall seconds> (the part is deleted);
      1: failed, the reason on stderr.
  python -I -m harmonify.toolchain.fetch [<limit>]
      prints the body (at most <limit> bytes, default 1 MB; exit 1 when longer): a publisher's record of its
      downloads. Exit 75: the server didn't answer in time.
  python -I -m harmonify.toolchain.fetch --size
      prints the file's size from the server's answer to a HEAD request (exit 1 when it gives none; 75 when it
      didn't answer in time).

Started with network.tool_env(): it reaches the address through HTTPS_PROXY (its login included) unless NO_PROXY
sends it direct, verified by this computer's certificates plus the company file."""

from __future__ import annotations

import hashlib
import http.client
import importlib.metadata
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from harmonify.system import files, network

BLOCK = 1 << 20
RECORD_MAX = 1 << 20
STALLED = 75  # any form's exit when its socket waited too long (the parent says download.stalled or no_answer).
# EX_TEMPFAIL: an exit no runtime gives on its own (Windows' C runtime exits 3 on abort(), a fatal Python error)


def _exit_with_parent() -> None:
    """Ends this child once its parent is gone (killed included): a stuck lookup can't outlive it."""
    parent = os.getppid()

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(1)
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()


def _request(url: str) -> urllib.request.Request:
    """Names harmonify: the Adoptium API refuses urllib's own User-Agent (403)."""
    try:
        version = importlib.metadata.version("harmonify")
    except importlib.metadata.PackageNotFoundError:
        version = "0"
    return urllib.request.Request(url, headers={"User-Agent": f"harmonify/{version}"})


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        if not newurl.lower().startswith("https://"):
            raise urllib.error.HTTPError(newurl, code, "a redirect away from https was refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _host(url: str) -> str:
    """The address's host only: an error never shows its path, query or login, where a token may be."""
    try:
        return urllib.parse.urlsplit(url).hostname or "?"
    except ValueError:
        return "?"


def _said(e: BaseException, url: str) -> str:
    """The reason the child prints, with any part of the address in it replaced by its host (http.client's
    invalid-address error quotes the path)."""
    if isinstance(e, http.client.InvalidURL):
        return f"not a valid address: {_host(url)}"
    text = str(getattr(e, "reason", None) or e)
    try:
        parts = urllib.parse.urlsplit(url)
        pieces = (url, parts.netloc, parts.path, parts.query)
    except ValueError:
        pieces = (url,)
    for piece in sorted(pieces, key=len, reverse=True):
        if len(piece) > 1:
            text = text.replace(piece, _host(url))
    return text


def _open(url: str, timeout: float, method: str = "GET") -> http.client.HTTPResponse:
    """Opens an https address only, redirects included: a download's integrity rests on the publisher's record,
    and this keeps every byte on TLS too."""
    if not url.lower().startswith("https://"):
        raise ValueError(f"not an https address: {_host(url)}")
    req = _request(url)
    req.method = method
    return network.env_opener(_HttpsOnly()).open(req, timeout=timeout)


def download(url: str, part: str, size: int, algo: str, want: str, stall: float) -> int:
    digest, done, shown = hashlib.new(algo if algo != "none" else "sha256"), 0, 0.0
    fd = files.open_in(Path(part).parent, Path(part).name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f, _open(url, stall) as r:
        while chunk := r.read1(BLOCK):
            done += len(chunk)
            if done > size:  # longer than the publisher says: refused like a wrong checksum
                break
            f.write(chunk)
            digest.update(chunk)
            if (now := time.monotonic()) - shown >= 0.25:
                print(done, flush=True)
                shown = now
        f.flush()
        os.fsync(f.fileno())
    print(done, flush=True)
    if done != size or (algo != "none" and digest.hexdigest() != want.lower()):
        os.unlink(part)
        return 2
    files.replace(part, part.removesuffix(".part"))
    files.fsync_dir(Path(part).parent)
    return 0


def _stalled(e: BaseException) -> bool:
    """Python's own socket timer ran out (no errno), also behind urllib's URLError: the stall, whichever timer ran out
    first. The OS's ETIMEDOUT (a firewall dropping packets fails the connect after ~21 s on Windows) is a failure that
    keeps its own words."""
    timeout = e if isinstance(e, TimeoutError) else getattr(e, "reason", None)
    return isinstance(timeout, TimeoutError) and timeout.errno is None


def main() -> None:
    # -I ignores PYTHONIOENCODING: the parent reads UTF-8, so a localised Windows OS error stays readable
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")  # type: ignore[union-attr]
    _exit_with_parent()
    args, url = sys.argv[1:], ""
    try:
        url = sys.stdin.readline().strip()
        if args == ["--size"]:
            with _open(url, 15, "HEAD") as r:
                size = int(r.headers.get("Content-Length") or 0)
            if size <= 0:
                raise ValueError("the server gave no size")
            print(size)
            sys.exit(0)
        if len(args) <= 1:
            limit = int(args[0]) if args else RECORD_MAX
            with _open(url, 15) as r:
                body = r.read(limit + 1)
            if len(body) > limit:  # cut, it would read as a broken record
                raise ValueError(f"longer than {limit} bytes")
            sys.stdout.buffer.write(body)
            sys.exit(0)
        part, size, check, stall = args
        algo, want = check.split(":", 1)
        sys.exit(download(url, part, int(size), algo, want, float(stall)))
    except (OSError, http.client.HTTPException, ValueError) as e:
        stalled = _stalled(e)
        if not stalled:
            print(_said(e, url), file=sys.stderr)
        if len(args) > 1:  # a download's part
            try:
                os.unlink(args[0])
            except OSError:
                pass
        sys.exit(STALLED if stalled else 1)


if __name__ == "__main__":
    main()
