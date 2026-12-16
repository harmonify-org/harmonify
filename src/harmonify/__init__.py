import logging
import sys

# Only a migration's run attaches a handler; without this one, Python's last-resort handler would print warnings
# into the agent's tool output and every command's terminal
logging.getLogger("harmonify").addHandler(logging.NullHandler())

if sys.platform == "win32":  # before any other harmonify code resolves a path
    from harmonify.system import files

    files.follow_untrusted_links()
