"""The Codex versions harmonify runs. Older than OLDEST is ✗ in doctor (with `codex update`); a newer one than any
harmonify was tested with is fine: the checks before a round stop one that really breaks."""

import sys

# Windows: 0.167 is the measured fix for MXC refusing HiSuite's CD-ROM drive.
OLDEST = "0.167.0" if sys.platform == "win32" else "0.164.0"
# the oldest Codex whose app-server harmonify ran a session on that stays open to the customer's messages;
# an older one runs its rounds with `exec`, and a message is given with the next round's start
SESSIONS = "0.177.3"
