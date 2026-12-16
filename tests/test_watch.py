"""The folder watch the mailbox waits on (system/watch.py): a wait ends when a file is renamed in, not at a poll."""

import os
import threading
import time

from harmonify.system import watch


def test_a_wait_ends_when_a_file_is_renamed_in_not_at_its_timeout(tmp_path):
    """The wait ends at the rename, well after the fallback's short tick and long before its timeout."""
    tmp = tmp_path / ".request"
    tmp.write_text("{}", encoding="utf-8")
    with watch.Folder(tmp_path) as w:
        threading.Timer(0.3, lambda: os.replace(tmp, tmp_path / "1-ab.json")).start()
        t0 = time.monotonic()
        w.wait(10)
        waited = time.monotonic() - t0
    assert 0.2 < waited < 5, waited
