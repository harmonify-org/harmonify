"""Start the trusted Codex host on its own desktop; Codex still sandboxes every command with MXC.

The Windows box layer owns the station, not this short-lived starter. Killing the
starter ends the host and its children through a Windows job, without restoring the broker's station too early.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys

from harmonify.system import win32
from harmonify.system.box import windows as api


def run(desktop: str, argv: list[str]) -> int:
    handles = api._std_handles()
    si = api._StartupInfoEx()
    si.StartupInfo.cb = ctypes.sizeof(api._StartupInfo)
    si.StartupInfo.lpDesktop = desktop
    si.StartupInfo.dwFlags = api.STARTF_USESTDHANDLES
    si.StartupInfo.hStdInput, si.StartupInfo.hStdOutput, si.StartupInfo.hStdError = handles
    pi = api._ProcessInformation()
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
    job = win32.job()
    try:
        if not api._k32.CreateProcessW(None, line, None, None, True, api.SUSPENDED, None, None,
                                      ctypes.byref(si), ctypes.byref(pi)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            try:
                win32.assign(job, pi.hProcess)
                if api._k32.ResumeThread(pi.hThread) == 0xFFFFFFFF:
                    raise ctypes.WinError(ctypes.get_last_error())
            except BaseException:
                api._k32.TerminateProcess(pi.hProcess, 1)
                raise
            finally:
                api._k32.CloseHandle(pi.hThread)
            api._k32.WaitForSingleObject(pi.hProcess, api.INFINITE)
            code = api.w.DWORD()
            if not api._k32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code)):
                raise ctypes.WinError(ctypes.get_last_error())
            return code.value - 2**32 if code.value >= 2**31 else code.value
        finally:
            api._k32.CloseHandle(pi.hProcess)
    finally:
        for handle in handles:
            api._k32.CloseHandle(handle)
        win32.close(job)


if __name__ == "__main__":
    try:
        sys.exit(run(sys.argv[1], sys.argv[2:]))
    except OSError as error:
        print(f"harmonify: Codex's sandbox host could not start: {error}. Open a terminal on the Windows desktop "
              "and try again. Migration stopped.", file=sys.stderr)
        sys.exit(126)
