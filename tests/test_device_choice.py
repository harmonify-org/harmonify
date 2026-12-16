"""devices.choice, the device choice every platform shares: the order of those that fit, and the next tried."""

import pytest

from harmonify import config
from harmonify.devices import choice


def test_the_devices_that_fit_come_first_in_the_platforms_order():
    lacks = {"a": ["NFC"], "b": [], "c": [], "d": ["API 30"]}
    assert choice.fitting_first(["a", "b", "c", "d"], lacks.get) == [
        ("b", []), ("c", []), ("a", ["NFC"]), ("d", ["API 30"])]


def test_only_the_failures_named_try_the_next():
    """The emulator names Unfit (it ended while booting, it failed its check): another error, such as a port another
    emulator took, ends the trying with its own text."""
    tried = []

    def start(c):
        tried.append(c)
        if c == "auto":
            raise choice.Unfit("it stopped while starting")
        return c

    assert choice.first_started(["auto", "software"], start, str, next_on=(choice.Unfit,)) == "software"

    def taken(c):
        tried.append(c)
        raise config.ConfigError("another Android emulator took port 5580")

    tried.clear()
    with pytest.raises(config.ConfigError, match="took port") as e:
        choice.first_started(["auto", "software"], taken, str, next_on=(choice.Unfit,))
    assert tried == ["auto"] and getattr(e.value, "key", None) != "device.none_started"
