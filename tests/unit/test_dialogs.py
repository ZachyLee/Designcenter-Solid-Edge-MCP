"""backends/dialogs.py: the scoped dismisser clicks only the dialog it was told about."""

from __future__ import annotations

import time

from solidedge_mcp.backends import dialogs


def _run(monkeypatch, windows, prefix):
    clicked: list[int] = []
    monkeypatch.setattr(dialogs, "_visible_dialogs", lambda: windows)
    monkeypatch.setattr(dialogs, "_click_ok", lambda hwnd: clicked.append(hwnd) or True)
    monkeypatch.setattr(dialogs, "_user32", lambda: object())
    with dialogs.dismiss_informational_dialog(prefix, poll_seconds=0.01) as d:
        time.sleep(0.08)
    return clicked, d


def test_the_named_dialog_is_clicked_and_counted(monkeypatch):
    windows = [(7, "Solid Edge", ["OK", "The Segments group of commands are replaced ..."])]
    clicked, d = _run(monkeypatch, windows, "The Segments group of commands")
    assert 7 in clicked
    assert d.dismissed >= 1


def test_other_dialogs_are_left_alone(monkeypatch):
    windows = [(8, "Solid Edge", ["OK", "This file exists. Do you want to overwrite it?"])]
    clicked, d = _run(monkeypatch, windows, "The Segments group of commands")
    assert clicked == []
    assert d.dismissed == 0


def test_without_user32_it_is_inert(monkeypatch):
    monkeypatch.setattr(dialogs, "_user32", lambda: None)
    with dialogs.dismiss_informational_dialog("x") as d:
        pass
    assert d.dismissed == 0


class _User32:
    def __init__(self, ok_item):
        self.ok_item = ok_item
        self.sent: list[int] = []

    def GetDlgItem(self, hwnd, item):  # noqa: N802
        return self.ok_item

    def SendMessageW(self, button, *rest):  # noqa: N802
        self.sent.append(button)


def test_ok_is_found_by_its_caption_when_the_box_has_no_idok(monkeypatch):
    """The "cannot be made" box of a refused edit has its OK at id 2 (Solid Edge 2026)."""
    user32 = _User32(ok_item=0)
    pressed: list[tuple[int, str]] = []
    monkeypatch.setattr(dialogs, "_user32", lambda: user32)
    monkeypatch.setattr(
        dialogs, "click_dialog_button", lambda hwnd, button: pressed.append((hwnd, button)) or True
    )
    assert dialogs._click_ok(9) is True
    assert pressed == [(9, "OK")] and user32.sent == []


def test_ok_with_idok_is_pressed_directly(monkeypatch):
    user32 = _User32(ok_item=55)
    monkeypatch.setattr(dialogs, "_user32", lambda: user32)
    assert dialogs._click_ok(9) is True
    assert user32.sent == [55]


def test_one_of_several_prefixes_is_enough(monkeypatch):
    windows = [(7, "Direct Modify", ["OK", "The attempted modification cannot be made. Change"])]
    prefixes = ("The requested modification", "The attempted modification")
    clicked, d = _run(monkeypatch, windows, prefixes)
    assert 7 in clicked and d.dismissed >= 1


_TIPS = (
    "Click OK to continue using Command Tips. Click Cancel to disable Command Tips.",
    "The Command Tips are currently providing information about the interface.",
)


def test_command_tips_is_cancelled_and_nothing_else_is(monkeypatch):
    pressed: list[tuple[int, str]] = []
    monkeypatch.setattr(
        dialogs, "click_dialog_button", lambda hwnd, button: pressed.append((hwnd, button)) or True
    )
    other = (3, "Solid Edge", ["This file exists. Do you want to overwrite it?", "OK", "Cancel"])
    monkeypatch.setattr(dialogs, "_visible_dialogs", lambda: [other])
    assert dialogs.close_command_tips() is False
    tips = (4, "Command Tips", [*_TIPS, "OK", "Cancel", "&Help"])
    monkeypatch.setattr(dialogs, "_visible_dialogs", lambda: [other, tips])
    assert dialogs.close_command_tips() is True
    assert pressed == [(4, "Cancel")]
