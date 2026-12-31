"""A call Solid Edge does not answer must not hang the server."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch

import pytest

from solidedge_mcp.backends import com_thread as com_thread_module
from solidedge_mcp.backends import dialogs
from solidedge_mcp.backends.com_thread import (
    CALL_TIMEOUT_ENV,
    DEFAULT_CALL_TIMEOUT,
    ComBusy,
    ComCallTimeout,
    ComThread,
    call_timeout_seconds,
    on_com_thread,
)
from solidedge_mcp.tools import _registry
from solidedge_mcp.tools import connection as connection_tools


@pytest.fixture
def worker(monkeypatch):
    """A private COM thread with a 0.2 s limit, shut down afterwards."""
    monkeypatch.setenv(CALL_TIMEOUT_ENV, "0.2")
    thread = ComThread()
    monkeypatch.setattr(com_thread_module, "com_thread", thread)
    release = threading.Event()
    yield thread, release
    release.set()
    thread.shutdown()


def _blocks_until(release: threading.Event):
    def stuck_call() -> str:
        release.wait(timeout=5)
        return "finished late"

    return stuck_call


class TestTimeoutSetting:
    def test_default(self, monkeypatch):
        monkeypatch.delenv(CALL_TIMEOUT_ENV, raising=False)
        assert call_timeout_seconds() == DEFAULT_CALL_TIMEOUT

    @pytest.mark.parametrize(("raw", "expected"), [("30", 30.0), ("0.5", 0.5), (" 45 ", 45.0)])
    def test_reads_the_environment(self, monkeypatch, raw, expected):
        monkeypatch.setenv(CALL_TIMEOUT_ENV, raw)
        assert call_timeout_seconds() == expected

    @pytest.mark.parametrize("raw", ["0", "-1"])
    def test_zero_or_negative_turns_the_limit_off(self, monkeypatch, raw):
        monkeypatch.setenv(CALL_TIMEOUT_ENV, raw)
        assert call_timeout_seconds() is None

    @pytest.mark.parametrize("raw", ["", "soon"])
    def test_nonsense_falls_back_to_the_default(self, monkeypatch, raw):
        monkeypatch.setenv(CALL_TIMEOUT_ENV, raw)
        assert call_timeout_seconds() == DEFAULT_CALL_TIMEOUT


class TestCommandTips:
    """The box that comes by itself is answered before a call and while one waits on it."""

    def test_the_box_a_call_waits_on_is_closed(self, worker, monkeypatch):
        thread, release = worker
        monkeypatch.setenv(CALL_TIMEOUT_ENV, "5")
        monkeypatch.setattr(com_thread_module, "_LOOK_SECONDS", 0.02)
        looks: list[int] = []

        def look() -> bool:
            looks.append(1)
            if len(looks) == 3:  # not there before the call; closing it lets the call go on
                release.set()
            return True

        monkeypatch.setattr(dialogs, "close_command_tips", look)
        assert thread.run(_blocks_until(release)) == "finished late"
        assert len(looks) >= 3

    def test_a_look_that_fails_does_not_cost_the_call(self, worker, monkeypatch):
        thread, _ = worker
        monkeypatch.setattr(dialogs, "close_command_tips", MagicMock(side_effect=OSError("no")))
        assert thread.run(lambda: 42) == 42


class TestComThreadRun:
    def test_a_quick_call_is_unaffected(self, worker):
        thread, _ = worker
        assert thread.run(lambda: 42) == 42
        assert thread.busy() is None

    def test_a_stuck_call_times_out_and_is_remembered(self, worker):
        thread, release = worker
        with pytest.raises(ComCallTimeout) as info:
            thread.run(_blocks_until(release))
        assert info.value.name == "stuck_call"
        assert thread.busy()["call"] == "stuck_call"

    def test_later_calls_are_refused_at_once_not_queued(self, worker):
        thread, release = worker
        with pytest.raises(ComCallTimeout):
            thread.run(_blocks_until(release))
        sent = []
        with pytest.raises(ComBusy) as info:
            thread.run(lambda: sent.append(1))
        assert info.value.name == "stuck_call"
        assert sent == []

    def test_calls_are_accepted_again_once_the_stuck_one_finishes(self, worker):
        thread, release = worker
        with pytest.raises(ComCallTimeout):
            thread.run(_blocks_until(release))
        release.set()
        thread._stuck[0].result(timeout=5)
        assert thread.busy() is None
        assert thread.run(lambda: "back") == "back"

    def test_a_timeout_error_raised_by_the_call_itself_is_not_a_hang(self, worker):
        thread, _ = worker

        def raises() -> None:
            raise TimeoutError("the tool's own")

        with pytest.raises(TimeoutError) as info:
            thread.run(raises)
        assert not isinstance(info.value, ComCallTimeout)
        assert thread.busy() is None

    def test_no_limit_waits_for_the_call(self, worker, monkeypatch):
        thread, release = worker
        monkeypatch.setenv(CALL_TIMEOUT_ENV, "0")
        threading.Timer(0.4, release.set).start()
        assert thread.run(_blocks_until(release)) == "finished late"


class TestOnComThread:
    def test_a_stuck_tool_returns_an_error_dict_with_the_dialogs(self, worker):
        _, release = worker
        dialog = {
            "hwnd": 7,
            "title": "Solid Edge",
            "text": ["Replace it?"],
            "buttons": ["Yes", "No"],
        }
        with patch.object(com_thread_module, "_solid_edge_dialogs", return_value=[dialog]):
            result = on_com_thread(_blocks_until(release))()
            assert result["timed_out"] is True
            assert result["busy_with"] == "stuck_call"
            assert result["dialogs"] == [dialog]
            assert "waiting for a dialog" in result["error"]

            refused = on_com_thread(lambda: "never runs")()
            assert refused["busy"] is True
            assert refused["error"].startswith("Not sent")

    def test_without_a_dialog_it_says_so(self, worker):
        _, release = worker
        with patch.object(com_thread_module, "_solid_edge_dialogs", return_value=[]):
            result = on_com_thread(_blocks_until(release))()
        assert "No dialog" in result["error"]

    def test_listing_dialogs_never_raises(self):
        with patch.dict("sys.modules", {"solidedge_mcp.managers": None}):
            assert com_thread_module._solid_edge_dialogs() == []


class TestDialogsOffWindows:
    def test_nothing_is_listed_and_nothing_is_clicked(self):
        with patch.object(dialogs, "_user32", return_value=None):
            assert dialogs.open_dialogs() == []
            assert dialogs.click_dialog_button(1, "OK") is False

    def test_only_the_given_process_is_listed(self):
        with (
            patch.object(dialogs, "_visible_dialogs", return_value=[(1, "A", []), (2, "B", [])]),
            patch.object(dialogs, "_window_process_id", side_effect=lambda h: {1: 100, 2: 200}[h]),
            patch.object(dialogs, "_dialog_children", return_value=(["text"], [(9, "OK")])),
        ):
            found = dialogs.open_dialogs(200)
        assert [d["hwnd"] for d in found] == [2]
        assert found[0]["buttons"] == ["OK"]

    def test_click_matches_the_caption_ignoring_case_and_ampersand(self):
        user32 = MagicMock()
        with (
            patch.object(dialogs, "_user32", return_value=user32),
            patch.object(dialogs, "_dialog_children", return_value=([], [(9, "Yes"), (10, "No")])),
        ):
            assert dialogs.click_dialog_button(1, "&no") is True
            assert dialogs.click_dialog_button(1, "Cancel") is False
        assert user32.SendMessageTimeoutW.call_count == 1


DIALOG = {"hwnd": 7, "title": "Solid Edge", "text": ["Replace it?"], "buttons": ["Yes", "No"]}


class TestManageDialog:
    def _tool(self, *, process_id=4242, dialogs_open=(DIALOG,), clicked=True):
        conn = MagicMock()
        conn.process_id = process_id
        return (
            patch.object(connection_tools, "connection", conn),
            patch.object(connection_tools, "open_dialogs", return_value=list(dialogs_open)),
            patch.object(connection_tools, "click_dialog_button", return_value=clicked),
        )

    def test_list_reports_dialogs_and_the_stuck_call(self):
        a, b, c = self._tool()
        with a, b as listing, c:
            result = connection_tools.manage_dialog()
        assert result["dialogs"] == [DIALOG]
        assert "busy" in result
        listing.assert_called_once_with(4242)

    def test_click_presses_the_button_on_the_only_dialog(self):
        a, b, c = self._tool()
        with a, b, c as click:
            result = connection_tools.manage_dialog(action="click", button="No")
        assert result["status"] == "clicked"
        click.assert_called_once_with(7, "No")

    def test_click_is_refused_before_connecting(self):
        a, b, c = self._tool(process_id=None)
        with a, b, c as click:
            result = connection_tools.manage_dialog(action="click", button="No")
        assert "connect" in result["error"]
        click.assert_not_called()

    def test_click_needs_a_button(self):
        a, b, c = self._tool()
        with a, b, c as click:
            assert "error" in connection_tools.manage_dialog(action="click")
        click.assert_not_called()

    def test_two_dialogs_need_an_hwnd(self):
        other = {**DIALOG, "hwnd": 8}
        a, b, c = self._tool(dialogs_open=(DIALOG, other))
        with a, b, c as click:
            ambiguous = connection_tools.manage_dialog(action="click", button="No")
            chosen = connection_tools.manage_dialog(action="click", button="No", hwnd=8)
        assert "Several dialogs" in ambiguous["error"]
        assert chosen["status"] == "clicked"
        click.assert_called_once_with(8, "No")

    def test_an_unknown_button_lists_the_real_ones(self):
        a, b, c = self._tool(clicked=False)
        with a, b, c:
            result = connection_tools.manage_dialog(action="click", button="Maybe")
        assert result["buttons"] == ["Yes", "No"]

    def test_no_dialog_open(self):
        a, b, c = self._tool(dialogs_open=())
        with a, b, c:
            assert (
                "no dialog" in connection_tools.manage_dialog(action="click", button="OK")["error"]
            )


class TestRegistration:
    def test_manage_dialog_does_not_go_through_the_com_thread(self):
        mcp = MagicMock()
        with patch.object(_registry, "on_com_thread") as marshal:
            _registry.register_tool(mcp, connection_tools.manage_dialog, com=False)
            marshal.assert_not_called()
            _registry.register_tool(mcp, connection_tools.manage_connection)
            marshal.assert_called_once()
