"""SwiftPM's zip downloader ignores proxy variables on macOS; fill its private cache through our HTTPS client."""

from __future__ import annotations

import http.client
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from harmonify.android.build import DiskFull
from harmonify.system import disk, files, network

LOG = logging.getLogger("harmonify.ios.artifacts")
FAILED = re.compile(r"failed downloading '(https://[^\s']{1,8192})' which is required by binary target '")


class Redirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, hosts: tuple[str, ...]):
        self.hosts = frozenset(hosts)

    def allows(self, url: str) -> bool:
        try:
            u = urlsplit(url)
            host = (u.hostname or "").lower() + (f":{u.port}" if u.port not in (None, 443) else "")
            return u.scheme == "https" and u.username is None and host in self.hosts
        except ValueError:
            return False

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        if not self.allows(newurl):
            raise urllib.error.HTTPError(newurl, code, "binary artifact redirect refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(root: Path, cache: Path, output: str, hosts: tuple[str, ...]) -> bool:
    allowed = Redirects(hosts)
    urls = list(dict.fromkeys(u for u in FAILED.findall(output)
                             if allowed.allows(u) and u.isascii() and urlsplit(u).path.lower().endswith(".zip")))
    if not urls:
        return False
    redirects = Redirects((*hosts, *(("release-assets.githubusercontent.com", "objects.githubusercontent.com")
                                    if "github.com" in hosts else ())))
    p = network.proxy()
    opener = network.opener(p.url(login=True) if isinstance(p, network.Proxy) else None,
                            p.bypass if isinstance(p, network.Proxy) else (), redirects)
    folder = (cache / "artifacts").relative_to(root)
    try:
        files.make_beneath(root, folder)
        for url in urls:
            part = folder / f".artifact-{secrets.token_hex(8)}"
            try:
                fd = files.open_beneath(root, part, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
                with os.fdopen(fd, "wb") as out, opener.open(urllib.request.Request(url), timeout=30) as response:
                    expected = response.headers.get("Content-Length")
                    size, deadline = 0, time.monotonic() + 90 * 60
                    while chunk := response.read(1 << 20):
                        if low := disk.low((cache,), need=disk.NEED + len(chunk)):
                            raise DiskFull(*low[0])
                        if time.monotonic() >= deadline:
                            raise TimeoutError("binary artifact download timed out")
                        out.write(chunk)
                        size += len(chunk)
                    if expected is not None and size != int(expected):
                        raise OSError("incomplete binary artifact download")
                    out.flush()
                    os.fsync(out.fileno())
                # SwiftPM uses the URL's C99 identifier as its cache key, then checks the manifest's checksum.
                key = re.sub(r"[^A-Za-z0-9_]", "_", url)
                files.rename_beneath(root, part, root, folder / key)
                LOG.info("Cached binary artifact from %s", urlsplit(url).hostname)
            finally:
                files.unlink_beneath(root, part)
    except (OSError, ValueError, http.client.HTTPException) as e:
        LOG.warning("Binary artifact download failed (%s)", type(e).__name__)
        return False
    return True
