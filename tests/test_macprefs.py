import itertools

import pytest

from harmonify.system import macprefs
from harmonify.system.macprefs import forced  # before `isolate` replaces it

pytestmark = pytest.mark.posix  # a company's managed settings on a Mac; Linux runs these too, as the quicker check

UNCONVERTIBLE = object()


class Answers:
    """CoreFoundation's side of forced(): what macOS answers for one key, and which objects it handed out."""

    def __init__(self, value, is_forced, refreshed=True):
        self.value, self.is_forced, self.refreshed = value, iter(is_forced), refreshed
        self.held: dict[int, object] = {}
        self.handles = itertools.count(1000)

    def __getattr__(self, name):
        call = getattr(self, "_" + name)
        fn = lambda *args: call(*args)  # noqa: E731 - forced() sets restype and argtypes on each function
        self.__dict__[name] = fn
        return fn

    def _hand_out(self, thing):
        self.held[handle := next(self.handles)] = thing
        return handle

    def _CFStringCreateWithCString(self, _, text, encoding):
        return self._hand_out(text.decode())

    def _CFPreferencesAppSynchronize(self, domain):
        return self.refreshed

    def _CFPreferencesAppValueIsForced(self, name, domain):
        return next(self.is_forced)

    def _CFPreferencesCopyAppValue(self, name, domain):
        return None if self.value is None else self._hand_out(self.value)

    def _CFStringGetTypeID(self):
        return 7

    def _CFGetTypeID(self, handle):
        return 7 if isinstance(self.held[handle], str) or self.held[handle] is UNCONVERTIBLE else 9

    def _CFStringGetLength(self, handle):
        return len(str(self.held[handle]))

    def _CFStringGetMaximumSizeForEncoding(self, length, encoding):
        return length * 3

    def _CFStringGetCString(self, handle, buf, size, encoding):
        if self.held[handle] is UNCONVERTIBLE:
            return False
        buf.value = self.held[handle].encode()
        return True

    def _CFRelease(self, handle):
        del self.held[handle]  # a second release of the same object fails here


@pytest.mark.parametrize("value,is_forced,want", [
    ("allow = ç中", [True, True], {"key": "allow = ç中"}),  # a profile forces text
    ("the user's own default", [False], {}),  # set, but no profile forces it
    ("the user's own default", [True, False], {}),  # the profile went away during the read: Codex ignores it too
    (None, [True], {}),  # forced, with nothing to read: as Codex, nothing
    (7, [True, True], {"key": None}),  # forced, not text: Codex refuses it ("must be a string")
    (UNCONVERTIBLE, [True, True], {"key": None}),
])
def test_forced_gives_what_macos_forces_and_releases_what_it_was_handed(value, is_forced, want, monkeypatch):
    cf = Answers(value, is_forced)
    monkeypatch.setattr(macprefs.ctypes, "CDLL", lambda path: cf)
    assert forced("com.example.app", ("key",)) == want
    assert cf.held == {}


def test_forced_stops_when_macos_cannot_refresh_the_preferences(monkeypatch):
    cf = Answers("text", [True, True], refreshed=False)
    monkeypatch.setattr(macprefs.ctypes, "CDLL", lambda path: cf)
    with pytest.raises(OSError):
        forced("com.example.app", ("key",))
    assert cf.held == {}
