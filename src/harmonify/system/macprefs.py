"""macOS: what a company's MDM profiles force for an app, read through CFPreferences as the app itself reads it: one
effective value per key, the user's profile over the computer's. The profile files under /Library/Managed Preferences
don't say which value wins, or whether macOS still forces it."""

from __future__ import annotations

import ctypes

UTF8 = 0x08000100  # kCFStringEncodingUTF8


def forced(app: str, keys: tuple[str, ...]) -> dict[str, str | None]:
    """Each of `keys` a profile forces for `app`, with its effective value; None for a forced value that isn't text.
    The steps are Codex's own (config/src/loader/macos.rs, application.rs). OSError when macOS can't be asked."""
    try:
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFPreferencesAppSynchronize.restype = cf.CFPreferencesAppValueIsForced.restype = ctypes.c_bool
        cf.CFPreferencesAppSynchronize.argtypes = [ctypes.c_void_p]
        cf.CFPreferencesAppValueIsForced.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFPreferencesCopyAppValue.restype = ctypes.c_void_p
        cf.CFPreferencesCopyAppValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFGetTypeID.restype = cf.CFStringGetTypeID.restype = ctypes.c_ulong
        cf.CFGetTypeID.argtypes = [ctypes.c_void_p]
        cf.CFStringGetLength.restype = cf.CFStringGetMaximumSizeForEncoding.restype = ctypes.c_long
        cf.CFStringGetLength.argtypes = [ctypes.c_void_p]
        cf.CFStringGetMaximumSizeForEncoding.argtypes = [ctypes.c_long, ctypes.c_uint32]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None
    except AttributeError as e:
        raise OSError(f"CoreFoundation: {e}") from None
    out: dict[str, str | None] = {}
    made = [cf.CFStringCreateWithCString(None, text.encode(), UTF8) for text in (app, *keys)]
    try:
        if not all(made):
            raise OSError("CoreFoundation: a name couldn't be made")
        domain, names = made[0], made[1:]
        # this process's view of the domain is refreshed first: harmonify asks again before every round
        if not cf.CFPreferencesAppSynchronize(domain):
            raise OSError(f"CoreFoundation: {app}'s preferences couldn't be refreshed")
        for key, name in zip(keys, names):
            if not cf.CFPreferencesAppValueIsForced(name, domain):
                continue
            value = cf.CFPreferencesCopyAppValue(name, domain)
            if not value:
                continue
            try:
                # the copy also finds the user's own defaults: one that stopped being forced meanwhile isn't a profile's
                if not cf.CFPreferencesAppValueIsForced(name, domain):
                    continue
                out[key] = None
                if cf.CFGetTypeID(value) == cf.CFStringGetTypeID():
                    size = cf.CFStringGetMaximumSizeForEncoding(cf.CFStringGetLength(value), UTF8) + 1
                    buf = ctypes.create_string_buffer(size)
                    if cf.CFStringGetCString(value, buf, size, UTF8):
                        out[key] = buf.value.decode("utf-8")
            finally:
                cf.CFRelease(value)
    finally:
        for one in made:
            if one:
                cf.CFRelease(one)
    return out
