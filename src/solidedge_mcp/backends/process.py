"""Solid Edge's process: is it alive, is it working, end it, start it again.

Plain Win32, no COM, so it answers while the COM thread waits on a Solid Edge
that stopped. Every fact below was seen on Solid Edge 2026 (24 Dec 2026):

- After a crash ``Edge.exe`` can stay alive without a window, and may even
  answer simple COM questions. It has to be ended before a new one starts.
- A COM call on a frozen Solid Edge never returns, until the process is ended.
- Processor time tells frozen from slow: it stands still when frozen and grew
  in every 2 s while a 5,598-part assembly opened. Windows' own "not
  responding" flag says yes to that healthy open and no to a frozen process.
- ``Edge.exe`` started directly is ready in 13 to 16 s.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .dialogs import _user32, _window_process_id
from .logging import get_logger

_logger = get_logger(__name__)

EXE_NAME = "edge.exe"
_PROCESS_TERMINATE = 0x0001
_QUERY_LIMITED = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
_THREAD_QUERY_LIMITED = 0x0800
_SNAP_PROCESS = 0x2
_DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def _kernel32() -> Any | None:
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.windll.kernel32
    # Handles are pointers: the default int return type would cut them.
    for name in ("CreateToolhelp32Snapshot", "OpenProcess", "OpenThread"):
        getattr(kernel32, name).restype = ctypes.c_void_p
    return kernel32


def processes() -> dict[int, tuple[int, str]]:
    """Every process: ``{pid: (parent pid, exe name in lower case)}``."""
    kernel32 = _kernel32()
    found: dict[int, tuple[int, str]] = {}
    if kernel32 is None:
        return found
    snapshot = ctypes.c_void_p(kernel32.CreateToolhelp32Snapshot(_SNAP_PROCESS, 0))
    entry = _ProcessEntry()
    entry.dwSize = ctypes.sizeof(_ProcessEntry)
    more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
    while more:
        found[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile.lower())
        more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    kernel32.CloseHandle(snapshot)
    return found


def solid_edges() -> list[int]:
    """The process ids of every running Solid Edge."""
    return [pid for pid, (_, name) in processes().items() if name == EXE_NAME]


def has_window(pid: int) -> bool:
    """True when the process shows a window. A crashed Solid Edge has none."""
    user32 = _user32()
    if user32 is None:
        return False
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    found: list[int] = []

    def on_window(hwnd: Any, _: Any) -> bool:
        if user32.IsWindowVisible(ctypes.c_void_p(hwnd)) and _window_process_id(hwnd) == pid:
            found.append(int(hwnd))
        return not found

    user32.EnumWindows(proto(on_window), 0)
    return bool(found)


def _times(kernel32: Any, handle: Any, read: Any) -> float:
    """Kernel plus user seconds of an open process or thread handle; closes it."""
    if not handle:
        return 0.0
    made, ended, kernel, user = (ctypes.c_uint64() for _ in range(4))
    ok = read(
        ctypes.c_void_p(handle),
        ctypes.byref(made),
        ctypes.byref(ended),
        ctypes.byref(kernel),
        ctypes.byref(user),
    )
    kernel32.CloseHandle(ctypes.c_void_p(handle))
    return (kernel.value + user.value) / 1e7 if ok else 0.0


def work_seconds(pid: int, com_thread_id: int | None = None) -> float:
    """Processor time spent on the running step: Solid Edge, the processes it
    started (a file translator), and this server's COM thread, which also works
    between two COM calls. The same number twice means nothing is happening.
    """
    kernel32 = _kernel32()
    if kernel32 is None:
        return 0.0
    ours = [pid] + [child for child, (parent, _) in processes().items() if parent == pid]
    total = sum(
        _times(
            kernel32, kernel32.OpenProcess(_QUERY_LIMITED, False, each), kernel32.GetProcessTimes
        )
        for each in ours
    )
    if com_thread_id is not None:
        thread = kernel32.OpenThread(_THREAD_QUERY_LIMITED, False, com_thread_id)
        total += _times(kernel32, thread, kernel32.GetThreadTimes)
    return round(total, 3)


def end(pid: int, wait_seconds: float = 15.0) -> bool:
    """End one Solid Edge at once, without saving. True when it is gone.

    A process id is used again by Windows, so anything that is not Solid Edge
    is left alone.
    """
    kernel32 = _kernel32()
    if kernel32 is None or pid not in solid_edges():
        return True
    handle = kernel32.OpenProcess(_PROCESS_TERMINATE, False, pid)
    if not handle:
        return False
    kernel32.TerminateProcess(ctypes.c_void_p(handle), 1)
    kernel32.CloseHandle(ctypes.c_void_p(handle))
    _logger.warning(f"Ended Solid Edge, process {pid}")
    until = time.monotonic() + wait_seconds
    while pid in solid_edges():
        if time.monotonic() >= until:
            return False
        time.sleep(0.2)
    return True


def start_command() -> str:
    """The path of ``Edge.exe``, from Solid Edge's own COM registration."""
    import winreg

    root = winreg.HKEY_CLASSES_ROOT  # type: ignore[attr-defined,unused-ignore]
    read = winreg.QueryValue  # type: ignore[attr-defined,unused-ignore]
    clsid = read(root, r"SolidEdge.Application\CLSID")
    command = str(read(root, rf"CLSID\{clsid}\LocalServer32")).strip()
    if command.startswith('"'):
        return command[1:].split('"')[0]
    return command[: command.lower().index(".exe") + 4]


def _user_environment() -> dict[str, str] | None:
    """The user's full environment, as a start from the desktop gives it.

    An MCP client may start this server with a handful of variables only, and
    Solid Edge must not start without, say, ProgramData or a licence setting.
    None (this server's own environment) when Windows does not give it.
    """
    try:
        import win32api
        import win32con
        import win32profile
        import win32security

        token = win32security.OpenProcessToken(
            win32api.GetCurrentProcess(), win32con.TOKEN_QUERY | win32con.TOKEN_DUPLICATE
        )
        return dict(win32profile.CreateEnvironmentBlock(token, False))
    except Exception as exc:
        _logger.warning(f"Solid Edge starts with this server's environment: {exc}")
        return None


def start() -> None:
    """Start Solid Edge on its own: it outlives this server and shares no pipe
    with it (stdout is the MCP connection)."""
    exe = start_command()
    subprocess.Popen(
        [exe],
        cwd=str(Path(exe).parent),
        env=_user_environment(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_DETACHED,
        close_fds=True,
    )
    _logger.info(f"Started {exe}")
