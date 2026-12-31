"""A single, long-lived COM worker thread.

COM interface pointers obtained on one apartment must not be used from another
thread without marshaling. FastMCP dispatches synchronous tool functions onto
an anyio worker-thread pool, so without intervention each tool call may run on
a different thread than the one that created the cached ``Application``,
``Document`` and ``Profile`` pointers held by the managers. That produces
``CO_E_NOTINITIALIZED`` on first use and ``RPC_E_WRONG_THREAD`` afterwards.

Every registered tool and resource is wrapped with :func:`on_com_thread`, which
marshals the call onto one dedicated STA thread that calls ``CoInitializeEx``
exactly once. Calls made while already on that thread run inline, so backend
code may call other backend code freely.

A call is given a time limit. Solid Edge answers a COM call only when its one
UI thread is free, and a modal dialog it raises during the call holds that
thread until somebody clicks: the call never returns and, with one worker
thread, neither does any call after it. A COM call cannot be cancelled, so the
limit does not stop the call; it stops the *wait*. The caller gets an error
naming the call and the dialogs Solid Edge has open, and until the stuck call
finishes every further call is refused at once instead of queueing behind it.
"""

from __future__ import annotations

import functools
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from typing import Any, ParamSpec, TypeVar

from solidedge_mcp.backends.logging import get_logger

_logger = get_logger(__name__)

P = ParamSpec("P")
R = TypeVar("R")

try:
    import pythoncom
except ImportError:  # pragma: no cover - non-Windows
    pythoncom = None

#: Seconds a caller waits for one COM call unless the environment says otherwise.
DEFAULT_CALL_TIMEOUT = 120.0
CALL_TIMEOUT_ENV = "SOLIDEDGE_MCP_CALL_TIMEOUT"

#: While a call runs, the "Command Tips" box is looked for this often.
_LOOK_SECONDS = 1.0


def _close_command_tips() -> None:
    """Answer the one box that comes by itself; see dialogs.close_command_tips."""
    try:
        from solidedge_mcp.backends.dialogs import close_command_tips

        close_command_tips()
    except Exception as exc:  # looking must never cost the call
        _logger.debug(f"Could not look for the Command Tips box: {exc}")


def call_timeout_seconds() -> float | None:
    """The time limit for one call, from ``SOLIDEDGE_MCP_CALL_TIMEOUT``.

    Unset or unreadable means the default; zero or a negative number turns the
    limit off (``None``), which restores the wait-for-ever behaviour.
    """
    raw = os.environ.get(CALL_TIMEOUT_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_CALL_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        _logger.warning(f"{CALL_TIMEOUT_ENV}={raw!r} is not a number; using the default")
        return DEFAULT_CALL_TIMEOUT
    return value if value > 0 else None


class ComCallTimeout(TimeoutError):
    """The call did not finish within the limit and is still running."""

    def __init__(self, name: str, seconds: float) -> None:
        super().__init__(f"{name} did not finish within {seconds:g} s")
        self.name = name
        self.seconds = seconds


class ComBusy(RuntimeError):
    """The call was not sent: an earlier call is still running."""

    def __init__(self, name: str, running_seconds: float) -> None:
        super().__init__(f"still busy with {name} after {running_seconds:.0f} s")
        self.name = name
        self.running_seconds = running_seconds


class ComThread:
    """Owns the one thread on which all COM traffic happens."""

    def __init__(self) -> None:
        self._executor: ThreadPoolExecutor | None = None
        self._thread_ident: int | None = None
        # Windows' own id of the thread, to read its processor time.
        self.native_id: int | None = None
        self._lock = threading.Lock()
        # The call a caller stopped waiting for: (future, name, monotonic start).
        self._stuck: tuple[Future[Any], str, float] | None = None

    def _initializer(self) -> None:
        self._thread_ident = threading.get_ident()
        self.native_id = threading.get_native_id()
        if pythoncom is not None:
            try:
                pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
                _logger.debug("COM apartment initialised on worker thread")
            except Exception as exc:  # already initialised, or non-COM host
                _logger.debug(f"CoInitializeEx skipped: {exc}")

    def _get_executor(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=1,
                    thread_name_prefix="solidedge-com",
                    initializer=self._initializer,
                )
            return self._executor

    def is_current(self) -> bool:
        """True when called from the COM worker thread itself."""
        return self._thread_ident is not None and threading.get_ident() == self._thread_ident

    def busy(self) -> dict[str, Any] | None:
        """The call that timed out and is still running, or None.

        ``{"call": name, "running_seconds": n}``. Cleared as soon as that call
        finishes, which is when Solid Edge is answering again.
        """
        with self._lock:
            if self._stuck is None:
                return None
            future, name, started = self._stuck
            if future.done():
                self._stuck = None
                _logger.info(f"The stuck call {name} has finished; accepting calls again")
                return None
            return {"call": name, "running_seconds": round(time.monotonic() - started, 1)}

    def run(self, fn: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
        """Run ``fn`` on the COM thread and return its result (or re-raise).

        Raises :class:`ComBusy` without sending the call while an earlier call
        that timed out is still running, and :class:`ComCallTimeout` when this
        call outlives the limit.
        """
        if self.is_current():
            return fn(*args, **kwargs)

        name = getattr(fn, "__name__", "call")
        stuck = self.busy()
        if stuck is not None:
            raise ComBusy(stuck["call"], stuck["running_seconds"])

        _close_command_tips()
        started = time.monotonic()
        future = self._get_executor().submit(fn, *args, **kwargs)
        limit = call_timeout_seconds()
        while True:
            left = None if limit is None else max(0.0, started + limit - time.monotonic())
            wait([future], timeout=_LOOK_SECONDS if left is None else min(left, _LOOK_SECONDS))
            if future.done():
                return future.result()
            if left is None or left > 0:
                _close_command_tips()
                continue
            if future.cancel():
                # Never started: it was queued behind a call that is still
                # running normally. Nothing was sent to Solid Edge.
                raise ComBusy("an earlier call", time.monotonic() - started)
            with self._lock:
                self._stuck = (future, name, started)
            _logger.warning(f"{name} exceeded {limit:g} s and is still running")
            raise ComCallTimeout(name, limit or 0.0)

    def shutdown(self) -> None:
        with self._lock:
            if self._executor is not None:
                self._executor.shutdown(wait=False)
                self._executor = None
                self._thread_ident = None
                self._stuck = None


com_thread = ComThread()


def _solid_edge_dialogs() -> list[dict[str, Any]]:
    """Dialogs Solid Edge has open, read without touching COM; [] if unknown."""
    try:
        from solidedge_mcp.backends.dialogs import open_dialogs
        from solidedge_mcp.managers import connection

        return open_dialogs(getattr(connection, "process_id", None))
    except Exception as exc:  # reporting must never mask the real problem
        _logger.debug(f"Could not list dialogs: {exc}")
        return []


_NEXT_STEP = (
    "Answer the dialog with manage_dialog(action='click', button=...) or in Solid "
    "Edge itself. The call that is stuck is not cancelled: it may still complete "
    "once the dialog is answered, so read the model's state before repeating it."
)


def stuck_result(exc: ComCallTimeout | ComBusy) -> dict[str, Any]:
    """The error dict a tool returns when Solid Edge is not answering."""
    dialogs = _solid_edge_dialogs()
    waiting = (
        " It is waiting for a dialog to be answered."
        if dialogs
        else " No dialog of Solid Edge was found; it may be computing."
    )
    if isinstance(exc, ComCallTimeout):
        return {
            "error": (
                f"Solid Edge did not answer {exc.name} within {exc.seconds:g} s and is "
                f"still working on it.{waiting}"
            ),
            "timed_out": True,
            "busy_with": exc.name,
            "dialogs": dialogs,
            "next_step": _NEXT_STEP,
        }
    return {
        "error": (
            f"Not sent: Solid Edge is still busy with {exc.name} "
            f"({exc.running_seconds:.0f} s so far).{waiting}"
        ),
        "busy": True,
        "busy_with": exc.name,
        "busy_seconds": round(exc.running_seconds, 1),
        "dialogs": dialogs,
        "next_step": _NEXT_STEP,
    }


def on_com_thread(fn: Callable[P, R]) -> Callable[P, R]:
    """Decorator: run ``fn`` on the COM worker thread.

    Preserves the signature and annotations (via ``functools.wraps`` and
    ``__wrapped__``) so FastMCP still derives the JSON schema from ``fn``.
    A call Solid Edge does not answer in time returns :func:`stuck_result`
    instead of blocking for ever.
    """

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return com_thread.run(fn, *args, **kwargs)
        except (ComCallTimeout, ComBusy) as exc:
            return stuck_result(exc)  # type: ignore[return-value]

    return wrapper
