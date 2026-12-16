"""The clipboard, through the system's own tool: pbcopy (macOS), clip (Windows), wl-copy then xclip (Linux). Nothing
installed for it: without a tool that works, copy() says False and the caller shows another way."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

from harmonify.system import host

TIMEOUT = 5


def _tools(text: str) -> list[tuple[list[str], bytes]]:
    """Each tool's command and the bytes it reads."""
    if sys.platform == "win32":  # clip reads UTF-16 when the text starts with its byte-order mark
        return [([host.system32("clip.exe")], ("﻿" + text).encode("utf-16-le"))]
    if sys.platform == "darwin":
        return [(["pbcopy"], text.encode())]
    return [(["wl-copy"], text.encode()), (["xclip", "-selection", "clipboard"], text.encode())]


def copy(text: str) -> bool:
    """`text` on the clipboard; False when no tool is there or each one failed."""
    for argv, data in _tools(text):
        if shutil.which(argv[0]) is None:
            continue
        env = os.environ | {"LC_CTYPE": "UTF-8"} if sys.platform == "darwin" else None  # pbcopy reads the locale's
        try:  # no pipes held: wl-copy and xclip stay behind to serve the clipboard
            done = subprocess.run(argv, input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=TIMEOUT, env=env)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if done.returncode == 0:
            return True
    return False
