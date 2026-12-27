"""Helpers for registering tools and resources with FastMCP.

Every registration goes through here so that:

* the callable is marshalled onto the single COM worker thread
  (:mod:`solidedge_mcp.backends.com_thread`);
* the server's event loop only waits for it (:func:`_off_the_loop`), so it
  still reads and answers other requests while Solid Edge works;
* lengths cross the MCP boundary in millimetres while the tool and backend
  code stays in metres (:mod:`solidedge_mcp.tools._units`);
* MCP tool annotations (``readOnlyHint`` / ``destructiveHint`` /
  ``idempotentHint``) are always set, so clients can gate destructive tools;
* tags are applied consistently, so a client can include or exclude whole
  categories (``part``, ``assembly``, ``draft``, ``sheet_metal`` ...).
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from typing import Any

import anyio.to_thread

from solidedge_mcp.backends.com_thread import on_com_thread
from solidedge_mcp.backends.errors import error_result
from solidedge_mcp.backends.measuring import warnings as watch_warnings
from solidedge_mcp.backends.volume_report import (
    Expectation,
    active_body_box,
    active_body_face_count,
    active_body_volume,
    annotate_box,
    annotate_faces,
    annotate_volume,
)

from ._units import in_millimetres, resource_in_millimetres

JSON_MIME = "application/json"


def _off_the_loop(fn: Callable[..., Any]) -> Callable[..., Awaitable[Any]]:
    """Run ``fn`` on a worker thread, away from the server's event loop.

    FastMCP calls a plain function on the event loop itself. A long Solid Edge
    step then blocked the whole server: ``manage_dialog`` and
    ``solid_edge_process`` could not answer during it, and when the client gave
    up on a request that was waiting, the server ended with
    ``BrokenResourceError`` (seen on Solid Edge 2026, 24 Dec 2026).
    """

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))

    return wrapper


def _reports_volume(fn: Callable[..., Any], expect: Expectation) -> Callable[..., Any]:
    """Add the body volume and its change to the tool's successful replies.

    ``create_extrude(operation="Cut")`` removes material although the tool is
    registered as one that adds it, so an explicit ``operation`` argument of
    ``Cut`` switches the expectation for that call.
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        expected: Expectation = expect
        if expect == "add" and str(kwargs.get("operation", "")).lower() == "cut":
            expected = "remove"
        before = active_body_volume()
        box_before = active_body_box()
        faces_before = active_body_face_count()
        result = fn(*args, **kwargs)
        result = annotate_volume(result, before, active_body_volume(), expected)
        result = annotate_box(result, box_before, active_body_box())
        return annotate_faces(result, faces_before, active_body_face_count())

    return wrapper


def _never_raises(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Turn an escaped exception into the error dict every tool promises.

    Backend methods catch their own COM errors, but a tool that reaches COM
    itself can still raise -- diagnose_api did, and FastMCP turned that into a
    protocol-level failure with a traceback instead of the
    ``{"error": ...}`` shape callers handle. One tool breaking that contract
    is one too many, so the guarantee is enforced here rather than trusted to
    every author.
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - the whole point is to catch all
            return error_result(exc, context=f"{fn.__name__} failed")

    return wrapper


def _checks_watches(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Add to the reply what the tool did to the limits the user asked to watch.

    After a failure too: an edit that ended in an error can have changed the model.
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        result = fn(*args, **kwargs)
        if isinstance(result, dict):
            result.update(watch_warnings())
        return result

    return wrapper


def tool_annotations(
    *,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
) -> dict[str, Any]:
    """Build an MCP ToolAnnotations dict. Solid Edge is a closed, local world."""
    return {
        "readOnlyHint": read_only,
        "destructiveHint": destructive,
        "idempotentHint": idempotent,
        "openWorldHint": False,
    }


def register_tool(
    mcp: Any,
    fn: Callable[..., Any],
    *,
    tags: set[str] | None = None,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
    volume: Expectation | None = None,
    com: bool = True,
) -> Any:
    """Register ``fn`` as an MCP tool, run on the COM thread, with annotations.

    ``com=False`` registers a tool that uses no COM and must answer even while
    the COM thread is stuck behind a Solid Edge dialog (``manage_dialog``).

    ``volume`` makes the tool's replies carry ``face_count``, ``volume_mm3`` and
    ``volume_change_mm3`` (see :mod:`solidedge_mcp.backends.volume_report`):
    ``add`` / ``remove`` also warn when the change goes the other way,
    ``change`` warns only when nothing changed, ``report`` never warns.

    Every tool is published in millimetres: ``in_millimetres`` converts its
    length arguments to the metres ``fn`` is written in, and the lengths in
    its reply back.
    """
    if volume is not None:
        fn = _reports_volume(fn, volume)
    guarded = _never_raises(in_millimetres(fn))
    if com and not read_only:
        guarded = _checks_watches(guarded)
    return mcp.tool(
        _off_the_loop(on_com_thread(guarded) if com else guarded),
        tags=tags,
        annotations=tool_annotations(
            read_only=read_only, destructive=destructive, idempotent=idempotent
        ),
    )


def register_resource(
    mcp: Any,
    uri: str,
    fn: Callable[..., Any],
    *,
    tags: set[str] | None = None,
    mime_type: str = JSON_MIME,
) -> Any:
    """Register ``fn`` as an MCP resource (or template), run on the COM thread.

    Its JSON reply is converted to millimetres like a tool's.
    """
    return mcp.resource(uri, mime_type=mime_type, tags=tags)(
        _off_the_loop(on_com_thread(resource_in_millimetres(fn)))
    )
