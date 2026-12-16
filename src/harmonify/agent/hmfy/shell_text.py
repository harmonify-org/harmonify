"""The AI's text on a phone's command line: only as octal escapes, at most BUDGET bytes of it per phone call."""

from __future__ import annotations

import re
import sys

BUDGET = 6000  # UTF-8 bytes of AI text in one phone call (4 characters each as escapes: well inside Windows' 32,767)


def check(texts: list[str], what: str) -> None:
    """Exits `refused: ...` before any phone call unless `texts` are UTF-8 (not a lone surrogate from the command
    line), hold no control character and are at most BUDGET bytes together; `what` names them in the answer."""
    try:
        size = sum(len(t.encode("utf-8")) for t in texts)
    except UnicodeEncodeError:
        sys.exit("refused: the text is not valid UTF-8")
    if any(re.search(r"[\x00-\x1f\x7f-\x9f]", t) for t in texts):
        sys.exit(f"refused: {what} can't hold control characters (a new line, a tab, ...)")
    if size > BUDGET:
        sys.exit(f"refused: more than {BUDGET} bytes in {what}")


def text_var(var: str, text: str) -> str:
    """Shell text setting `var` to `text`, rebuilt on the phone from one octal escape per UTF-8 byte (printf's only
    argument). The `x` keeps the trailing new lines `$(...)` would drop; it is cut off after."""
    octal = "".join(f"\\{b:03o}" for b in text.encode("utf-8"))
    return f"{var}=\"$(printf '{octal}x')\"; {var}=\"${{{var}%x}}\""


def chunks(text: str, limit: int = BUDGET) -> list[str]:
    """Consecutive pieces of `text` of at most `limit` UTF-8 bytes each, never splitting a character; exits
    `refused: ...` on a text that isn't UTF-8 (a lone surrogate from the command line), before any phone call."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        sys.exit("refused: the text is not valid UTF-8")
    out: list[str] = []
    piece: list[str] = []
    size = 0
    for ch in text:
        n = len(ch.encode("utf-8"))
        if size + n > limit:
            out.append("".join(piece))
            piece, size = [], 0
        piece.append(ch)
        size += n
    if piece:
        out.append("".join(piece))
    return out
