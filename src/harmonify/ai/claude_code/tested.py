"""The Claude Code versions harmonify runs. Older than OLDEST is ✗ in doctor (with `claude update`); a newer one than any
harmonify was tested with is fine. One whose sandbox really breaks: on Windows the check before each round stops it;
elsewhere the round ends when Claude Code's sandbox can't start."""

OLDEST = "2.1.319"  # the sandbox route's settings (failIfUnavailable, allowUnsandboxedCommands, denyRead, credentials)
