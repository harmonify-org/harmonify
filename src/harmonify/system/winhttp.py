"""Windows' proxy settings through WinHTTP (ctypes, Windows only): the per-user settings browsers use, the proxy a
proxy script or auto-detection picks for one address, the machine-wide setting (`netsh winhttp set proxy`), and the
user's region. Every string Windows returns is freed with GlobalFree."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

NO_PROXY, NAMED_PROXY = 1, 3  # WINHTTP_ACCESS_TYPE_*
AUTO_DETECT, CONFIG_URL = 1, 2  # WINHTTP_AUTOPROXY_*
DETECT_DHCP_AND_DNS = 1 | 2  # WINHTTP_AUTO_DETECT_TYPE_DHCP | _DNS_A
LOGIN_FAILURE = 12015  # ERROR_WINHTTP_LOGIN_FAILURE: the script's server asked for a login


class _UserConfig(ctypes.Structure):  # WINHTTP_CURRENT_USER_IE_PROXY_CONFIG; pointers kept raw so they can be freed
    _fields_ = [("auto_detect", wintypes.BOOL), ("auto_config_url", ctypes.c_void_p), ("proxy", ctypes.c_void_p),
                ("bypass", ctypes.c_void_p)]


class _Info(ctypes.Structure):  # WINHTTP_PROXY_INFO
    _fields_ = [("access_type", wintypes.DWORD), ("proxy", ctypes.c_void_p), ("bypass", ctypes.c_void_p)]


class _Options(ctypes.Structure):  # WINHTTP_AUTOPROXY_OPTIONS
    _fields_ = [("flags", wintypes.DWORD), ("auto_detect_flags", wintypes.DWORD),
                ("auto_config_url", wintypes.LPCWSTR), ("reserved", ctypes.c_void_p),
                ("reserved2", wintypes.DWORD), ("auto_logon", wintypes.BOOL)]


def _dll() -> ctypes.WinDLL:  # type: ignore[name-defined]
    w = ctypes.WinDLL("winhttp", use_last_error=True)  # type: ignore[attr-defined]
    w.WinHttpOpen.restype = ctypes.c_void_p
    w.WinHttpOpen.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    w.WinHttpCloseHandle.argtypes = [ctypes.c_void_p]
    w.WinHttpSetTimeouts.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    w.WinHttpGetProxyForUrl.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(_Options),
                                        ctypes.POINTER(_Info)]
    return w


def _take(ptr: int | None) -> str:
    """The string at `ptr` ('' for none), freed."""
    if not ptr:
        return ""
    try:
        return ctypes.wstring_at(ptr)
    finally:
        ctypes.windll.kernel32.GlobalFree(ctypes.c_void_p(ptr))  # type: ignore[attr-defined]


def user_settings() -> tuple[bool, str, str, str]:
    """(auto-detect, script URL, manual proxy, bypass list) of the current user (the WinINET settings)."""
    c = _UserConfig()
    if not _dll().WinHttpGetIEProxyConfigForCurrentUser(ctypes.byref(c)):
        return False, "", "", ""
    return bool(c.auto_detect), _take(c.auto_config_url), _take(c.proxy), _take(c.bypass)


def for_url(url: str, auto_detect: bool, script: str) -> tuple[str, str] | None:
    """(proxy, bypass) the proxy script or auto-detection picks for `url`: ('', '') for DIRECT; None when no script
    was found or it failed. Windows' own login is offered only on the one retry after the script's server asked for
    one."""
    w = _dll()
    session = w.WinHttpOpen("harmonify", NO_PROXY, None, None, 0)
    if not session:
        return None
    try:
        w.WinHttpSetTimeouts(session, 5000, 5000, 5000, 5000)
        options = _Options(flags=(AUTO_DETECT if auto_detect else 0) | (CONFIG_URL if script else 0),
                           auto_detect_flags=DETECT_DHCP_AND_DNS if auto_detect else 0,
                           auto_config_url=script or None)
        info = _Info()
        ok = w.WinHttpGetProxyForUrl(session, url, ctypes.byref(options), ctypes.byref(info))
        if not ok and ctypes.get_last_error() == LOGIN_FAILURE:  # type: ignore[attr-defined]
            options.auto_logon = True
            ok = w.WinHttpGetProxyForUrl(session, url, ctypes.byref(options), ctypes.byref(info))
        if not ok:
            return None
        proxy, bypass = _take(info.proxy), _take(info.bypass)
        return (proxy if info.access_type == NAMED_PROXY else ""), bypass
    finally:
        w.WinHttpCloseHandle(session)


def machine() -> tuple[str, str]:
    """(proxy, bypass) of the machine-wide WinHTTP setting; ('', '') when none."""
    info = _Info()
    if not _dll().WinHttpGetDefaultProxyConfiguration(ctypes.byref(info)):
        return "", ""
    proxy, bypass = _take(info.proxy), _take(info.bypass)
    return (proxy if info.access_type == NAMED_PROXY else ""), bypass


def region() -> str:
    """The user's region as two letters (CN), '' when unknown."""
    buf = ctypes.create_unicode_buffer(16)
    return buf.value if ctypes.windll.kernel32.GetUserDefaultGeoName(buf, 16) else ""  # type: ignore[attr-defined]
