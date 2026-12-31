"""Dismiss one known informational dialog while a COM call runs.

Solid Edge has a single UI thread. A modal it raises during a COM call blocks
that call until somebody clicks, and ``DisplayAlerts`` does not suppress every
one: ``StructuralFrames.Add`` raises an informational "The Segments group of
commands are replaced with the 3D Draw group ..." box (OK, plus "Do not show
this message again") the first time in a session, and the call sat on it for
as long as it took to click OK (Solid Edge 2026). The second frame in the
session raised nothing.

This is deliberately narrow: it watches, for the duration of one call, for a
``#32770`` dialog whose text starts with a given prefix, and clicks its OK.
Anything else is left alone -- an unexpected dialog is information, not
something to click through blindly.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from typing import Any

from .logging import get_logger

_logger = get_logger(__name__)

_DIALOG_CLASS = "#32770"
_BUTTON_CLASS = "button"
_BM_CLICK = 0x00F5
_IDOK = 1
_SMTO_ABORTIFHUNG = 0x0002


def _user32() -> Any | None:
    if sys.platform != "win32":
        return None
    return getattr(ctypes, "windll", None) and ctypes.windll.user32


def _visible_dialogs() -> list[tuple[int, str, list[str]]]:
    """Every visible ``#32770`` window: (hwnd, title, child texts)."""
    user32 = _user32()
    if user32 is None:
        return []
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    found: list[tuple[int, str, list[str]]] = []

    def on_window(hwnd: Any, _: Any) -> bool:
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        if cls.value == _DIALOG_CLASS and user32.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, title, 512)
            texts: list[str] = []

            def on_child(child: Any, _: Any) -> bool:
                text = ctypes.create_unicode_buffer(1024)
                user32.GetWindowTextW(child, text, 1024)
                if text.value:
                    texts.append(text.value)
                return True

            user32.EnumChildWindows(hwnd, proto(on_child), 0)
            found.append((int(hwnd), title.value, texts))
        return True

    user32.EnumWindows(proto(on_window), 0)
    return found


def _click_ok(hwnd: int) -> bool:
    user32 = _user32()
    if user32 is None:
        return False
    button = user32.GetDlgItem(hwnd, _IDOK)
    if not button:
        # Not every box gives its OK the id IDOK: the "The requested modification
        # cannot be made." box of a refused synchronous edit has it at id 2
        # (Solid Edge 2026), so the call sat on the box until someone clicked.
        return click_dialog_button(hwnd, "OK")
    user32.SendMessageW(button, _BM_CLICK, 0, 0)
    return True


class dismiss_informational_dialog:
    """While active, click OK on the dialog whose text starts with (one of) ``text_prefix``."""

    def __init__(self, text_prefix: str | tuple[str, ...], poll_seconds: float = 0.2) -> None:
        self.text_prefix = text_prefix
        self.poll_seconds = poll_seconds
        self.dismissed = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _watch(self) -> None:
        while not self._stop.is_set():
            for hwnd, title, texts in _visible_dialogs():
                if any(t.startswith(self.text_prefix) for t in texts) and _click_ok(hwnd):
                    self.dismissed += 1
                    _logger.info(f"Dismissed the informational dialog {title!r}: {texts[:1]}")
            time.sleep(self.poll_seconds)

    def __enter__(self) -> dismiss_informational_dialog:
        if _user32() is not None:
            self._thread = threading.Thread(
                target=self._watch, name="dialog-dismisser", daemon=True
            )
            self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


# --- Reading and answering dialogs while a COM call is stuck -----------------
#
# Everything below is plain Win32 on the caller's own thread. It needs neither
# COM nor the worker thread, which is the point: it is what still works when
# the worker is blocked behind the very dialog being read.


def _window_process_id(hwnd: int) -> int | None:
    user32 = _user32()
    if user32 is None:
        return None
    pid = ctypes.c_ulong(0)
    user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    return int(pid.value) or None


def _dialog_children(hwnd: int) -> tuple[list[str], list[tuple[int, str]]]:
    """(static texts, [(button hwnd, caption)]) of one dialog."""
    user32 = _user32()
    texts: list[str] = []
    buttons: list[tuple[int, str]] = []
    if user32 is None:
        return texts, buttons
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def on_child(child: Any, _: Any) -> bool:
        text = ctypes.create_unicode_buffer(1024)
        user32.GetWindowTextW(child, text, 1024)
        if not text.value:
            return True
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(child, cls, 64)
        if cls.value.lower() == _BUTTON_CLASS:
            buttons.append((int(child), text.value.replace("&", "")))
        else:
            texts.append(text.value)
        return True

    user32.EnumChildWindows(ctypes.c_void_p(hwnd), proto(on_child), 0)
    return texts, buttons


def open_dialogs(process_id: int | None = None) -> list[dict[str, Any]]:
    """Visible dialog boxes: ``hwnd``, ``title``, ``text``, ``buttons``, ``process_id``.

    With ``process_id`` only that process's dialogs are returned, which is how
    the caller keeps to Solid Edge's own. Without it every visible dialog on
    the desktop is listed, each with the process it belongs to.
    """
    found: list[dict[str, Any]] = []
    for hwnd, title, _ in _visible_dialogs():
        owner = _window_process_id(hwnd)
        if process_id is not None and owner != process_id:
            continue
        texts, buttons = _dialog_children(hwnd)
        found.append(
            {
                "hwnd": hwnd,
                "title": title,
                "text": texts,
                "buttons": [caption for _, caption in buttons],
                "process_id": owner,
            }
        )
    return found


def click_dialog_button(hwnd: int, button: str) -> bool:
    """Press the button captioned ``button`` (case and '&' ignored) on a dialog.

    Uses SendMessageTimeout so a dialog that does not respond cannot hang the
    caller. Returns False when the dialog has no such button.
    """
    user32 = _user32()
    if user32 is None:
        return False
    wanted = button.replace("&", "").strip().lower()
    _, buttons = _dialog_children(hwnd)
    for button_hwnd, caption in buttons:
        if caption.strip().lower() == wanted:
            result = ctypes.c_size_t(0)
            user32.SendMessageTimeoutW(
                ctypes.c_void_p(button_hwnd),
                _BM_CLICK,
                0,
                0,
                _SMTO_ABORTIFHUNG,
                2000,
                ctypes.byref(result),
            )
            _logger.info(f"Clicked {caption!r} on dialog {hwnd}")
            return True
    return False


def close_command_tips() -> bool:
    """Press Cancel on Solid Edge 2027's "Command Tips" box; True when it was there.

    A new user's Solid Edge shows it once, by itself, in the middle of the work. Until it is
    answered every COM call is rejected (0x80010001) or, worse, reads as "no such member"
    (31 Dec 2026). Cancel turns the tips off and Solid Edge remembers that. Known by its
    English title and text; every other dialog is left alone.
    """
    for hwnd, title, texts in _visible_dialogs():
        if title == "Command Tips" and any("Click Cancel to disable" in text for text in texts):
            return click_dialog_button(hwnd, "Cancel")
    return False
