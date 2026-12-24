"""solid_edge_process: check and restart, with Windows and COM stood in for."""

from unittest.mock import MagicMock, patch

import pytest

from solidedge_mcp.backends import errors
from solidedge_mcp.backends.com_thread import ComBusy
from solidedge_mcp.tools import connection as tools


class World:
    """The Solid Edge processes of one computer: pid -> shows a window."""

    def __init__(self, known, **running):
        self.running = {int(k[1:]): window for k, window in running.items()}
        self.connection = MagicMock(process_id=known)
        self.connection.connect.return_value = {"status": "connected"}
        self.connection.get_info.return_value = {"documents_count": 0}
        self.started = 0
        self.com_calls = []

    def end(self, pid):
        self.running.pop(pid, None)
        return True

    def start(self):
        self.started += 1
        self.running[900] = True

    def com(self, step):
        self.com_calls.append(step.__name__)
        return step()


@pytest.fixture
def world():
    def make(known, **running):
        w = World(known, **running)
        process = MagicMock()
        process.solid_edges.side_effect = lambda: list(w.running)
        process.has_window.side_effect = lambda pid: w.running[pid]
        process.end.side_effect = w.end
        process.start.side_effect = w.start
        process.work_seconds.return_value = 12.5
        thread = MagicMock(native_id=77)
        thread.run.side_effect = lambda step: w.com(step)
        thread.busy.return_value = None
        w.process, w.thread = process, thread
        for name, value in (
            ("process", process),
            ("connection", w.connection),
            ("com_thread", thread),
            ("open_dialogs", MagicMock(return_value=[])),
            ("time", MagicMock(monotonic=MagicMock(side_effect=range(10_000)))),
        ):
            p = patch.object(tools, name, value)
            p.start()
            patches.append(p)
        return w

    patches = []
    yield make
    for p in patches:
        p.stop()


def test_check_reports_a_healthy_solid_edge(world):
    w = world(5, p5=True)
    result = tools.solid_edge_process()
    assert (result["running"], result["window"], result["work_seconds"]) == (True, True, 12.5)
    w.process.work_seconds.assert_called_once_with(5, 77)
    assert w.com_calls == []  # it must answer while the COM thread is stuck


def test_check_sees_a_crash_that_left_the_process_behind(world):
    world(5, p5=False)
    result = tools.solid_edge_process()
    assert result["running"] is True
    assert result["window"] is False


def test_check_sees_that_the_known_one_is_gone_though_another_runs(world):
    world(5, p6=True)
    assert tools.solid_edge_process()["running"] is False


def test_restart_ends_the_known_one_and_starts_a_new_one(world):
    w = world(5, p5=True)
    result = tools.solid_edge_process("restart")
    assert result["status"] == "restarted"
    assert result["ended"] == [5]
    assert w.started == 1
    # The old pointers are dropped before the new Solid Edge is asked anything.
    assert w.com_calls[0] == "_forget"
    w.connection.forget.assert_called_once()
    w.connection.connect.assert_called_with(start_if_needed=False)


def test_restart_also_ends_what_an_earlier_crash_left_behind(world):
    w = world(5, p4=False, p5=False)
    assert tools.solid_edge_process("restart")["ended"] == [4, 5]
    assert w.started == 1


def test_restart_uses_a_solid_edge_somebody_opened_and_does_not_end_it(world):
    w = world(5, p6=True)
    result = tools.solid_edge_process("restart")
    assert result["ended"] == []
    assert result["started"] is False
    assert w.started == 0
    assert 6 in w.running


def test_restart_waits_for_the_hung_call_to_come_back(world):
    w = world(5, p5=True)
    answers = [ComBusy("open_document", 40.0), None]

    def run(step):
        error = answers.pop(0) if answers else None
        if error:
            raise error
        return w.com(step)

    w.thread.run.side_effect = run
    assert tools.solid_edge_process("restart")["status"] == "restarted"


def test_restart_waits_until_solid_edge_answers(world):
    w = world(5, p5=True)
    w.connection.connect.side_effect = [{"status": "error"}, {"status": "error"}] + [
        {"status": "connected"}
    ] * 5
    assert tools.solid_edge_process("restart")["status"] == "restarted"
    assert w.connection.connect.call_count == 3


def test_restart_that_never_answers_is_an_error(world):
    w = world(5, p5=True)
    w.connection.connect.return_value = {"status": "error"}
    assert "did not answer" in tools.solid_edge_process("restart")["error"]


def test_a_solid_edge_that_cannot_be_ended_is_an_error_and_starts_nothing(world):
    w = world(5, p5=True)
    w.process.end.side_effect = lambda pid: False
    assert "could not be ended" in tools.solid_edge_process("restart")["error"]
    assert w.started == 0


@pytest.mark.parametrize("busy", [0x8001010A, 0x80010001])
def test_busy_is_not_gone(busy):
    assert busy not in errors.DISCONNECTED_HRESULTS
