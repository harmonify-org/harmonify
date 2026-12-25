import pytest
from harmonify.devices import iphone

pytestmark = pytest.mark.posix  # iOS apps migrate only on a Mac; Linux runs these too, as the quicker check

# `xcrun devicectl list devices --json-output` from a real iPhone 12 on iOS 18.7.8 (name changed), trimmed to the
# fields read, beside a Simulator and a paired phone that isn't plugged in
LISTED = {"result": {"devices": [
    {"hardwareProperties": {"reality": "physical", "platform": "iOS", "udid": "00000000-0000000000000001"},
     "connectionProperties": {"pairingState": "paired", "tunnelState": "connected", "transportType": "wired"},
     "deviceProperties": {"name": "Test iPhone", "osVersionNumber": "18.7.8", "developerModeStatus": "enabled"}},
    {"hardwareProperties": {"reality": "simulated", "platform": "iOS", "udid": "AAAAAAAA-1111-4222-8333-444444444444"},
     "connectionProperties": {}, "deviceProperties": {"name": "iPhone 17 Pro", "osVersionNumber": "26.2"}},
    {"hardwareProperties": {"reality": "physical", "platform": "iOS", "udid": "00008110-001234567890801E"},
     "connectionProperties": {"pairingState": "paired", "tunnelState": "unavailable"},
     "deviceProperties": {"name": "Away iPhone", "osVersionNumber": "26.1", "developerModeStatus": "disabled"}},
]}}


def test_phones_are_the_plugged_in_real_iphones():
    assert iphone.parse(LISTED) == [iphone.Phone("00000000-0000000000000001", "Test iPhone", "18.7.8", True)]
