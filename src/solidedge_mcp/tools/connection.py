"""Connection tools for Solid Edge MCP."""

import time
from typing import Any, Literal

from solidedge_mcp.backends import process
from solidedge_mcp.backends.com_thread import ComBusy, ComCallTimeout, com_thread
from solidedge_mcp.backends.dialogs import click_dialog_button, open_dialogs
from solidedge_mcp.backends.validation import guard_overwrite, validate_path
from solidedge_mcp.managers import connection
from solidedge_mcp.tools._registry import register_tool

# === Composite: manage_connection ===


def manage_connection(
    action: Literal["connect", "disconnect", "quit", "activate"] = "connect",
    start_if_needed: bool = True,
) -> dict[str, Any]:
    """Manage the Solid Edge application connection.

    connect: attach to a running instance (start_if_needed launches one).
    disconnect: drop the COM reference. quit: exit Solid Edge (unsaved work
    may be lost). activate: bring the window to the foreground.
    """
    match action:
        case "connect":
            return connection.connect(start_if_needed=start_if_needed)
        case "disconnect":
            return connection.disconnect()
        case "quit":
            return connection.quit_application()
        case "activate":
            return connection.activate_application()
        case _:
            return {"error": f"Unknown action: {action}"}


# === Composite: app_command ===


def app_command(
    action: Literal["start", "abort", "idle"],
    command_id: int = 0,
    abort_all: bool = True,
) -> dict[str, Any]:
    """Drive the Solid Edge command engine.

    start: run command_id (Solid Edge command constant).
    abort: cancel the running command (abort_all cancels nested ones too).
    idle: let Solid Edge process pending events.
    """
    match action:
        case "start":
            return connection.start_command(command_id=command_id)
        case "abort":
            return connection.abort_command(abort_all=abort_all)
        case "idle":
            return connection.do_idle()
        case _:
            return {"error": f"Unknown action: {action}"}


# === Composite: app_config ===


def app_config(
    property: Literal[
        "set_performance",
        "get_environment",
        "get_status_bar",
        "set_status_bar",
        "get_visible",
        "set_visible",
        "get_global",
        "set_global",
        "get_template",
        "set_template",
    ],
    delay_compute: bool | None = None,
    screen_updating: bool | None = None,
    interactive: bool | None = None,
    display_alerts: bool | None = None,
    text: str = "",
    visible: bool = True,
    parameter: int = 0,
    value: float = 0.0,
    doc_type: int = 1,
    template_path: str = "",
) -> dict[str, Any]:
    """Get or set application-level settings.

    set_performance: delay_compute/screen_updating/interactive/display_alerts
    (None leaves a flag unchanged). set_status_bar: text. set_visible: visible.
    get_global/set_global: parameter (ApplicationGlobalConstants) [+ value].
    get_template/set_template: doc_type 1=Part, 2=Draft, 3=Assembly,
    4=SheetMetal [+ template_path].
    """
    match property:
        case "set_performance":
            return connection.set_performance_mode(
                delay_compute=delay_compute,
                screen_updating=screen_updating,
                interactive=interactive,
                display_alerts=display_alerts,
            )
        case "get_environment":
            return connection.get_active_environment()
        case "get_status_bar":
            return connection.get_status_bar()
        case "set_status_bar":
            return connection.set_status_bar(text=text)
        case "get_visible":
            return connection.get_visible()
        case "set_visible":
            return connection.set_visible(visible=visible)
        case "get_global":
            return connection.get_global_parameter(parameter=parameter)
        case "set_global":
            return connection.set_global_parameter(parameter=parameter, value=value)
        case "get_template":
            return connection.get_default_template_path(doc_type=doc_type)
        case "set_template":
            return connection.set_default_template_path(
                doc_type=doc_type, template_path=template_path
            )
        case _:
            return {"error": f"Unknown property: {property}"}


# === Standalone tools ===


def convert_by_file_path(
    input_path: str, output_path: str, overwrite: bool = False
) -> dict[str, Any]:
    """Convert a CAD file by extension (e.g. .par -> .step) -- refused on Solid Edge
    2026, where Application.ConvertByFilePath writes nothing; open the file and use
    export_file.

    input_path must exist and output_path must not, unless overwrite=true:
    Solid Edge answers a missing input or an existing output with a modal
    prompt that blocks every later call.
    """
    input_path, err = validate_path(input_path, must_exist=True)
    if err:
        return err
    output_path, err = validate_path(output_path, must_exist=False)
    if err:
        return err
    err = guard_overwrite(output_path, overwrite)
    if err:
        return err
    return connection.convert_by_file_path(input_path=input_path, output_path=output_path)


def arrange_windows(style: int = 1) -> dict[str, Any]:
    """Arrange open document windows. style: 1=Tiled, 2=Horizontal, 4=Vertical, 8=Cascade."""
    return connection.arrange_windows(style=style)


def get_active_command() -> dict[str, Any]:
    """Return the currently active Solid Edge command (read-only)."""
    return connection.get_active_command()


def run_macro(filename: str) -> dict[str, Any]:
    """Run a VBA macro file (.vba/.exe path) in Solid Edge.

    The file must exist. Solid Edge answers a missing one with a modal dialog
    titled with the path, which blocks the server until somebody clicks it.
    """
    filename, err = validate_path(filename, must_exist=True)
    if err:
        return err
    return connection.run_macro(filename=filename)


# === Registration ===


# === manage_dialog ===


def manage_dialog(
    action: Literal["list", "click"] = "list",
    button: str = "",
    hwnd: int = 0,
) -> dict[str, Any]:
    """List or answer the dialog boxes Solid Edge has open; works while it is busy.

    A call that returns timed_out or busy means Solid Edge is not answering,
    usually because a dialog waits for a click. list: its visible dialogs
    (hwnd, title, text, buttons) and the call the server is stuck on, if any.
    click: press 'button' (a caption from the list, e.g. 'OK' or 'No') on the
    dialog 'hwnd', or on the only open dialog when hwnd is 0. Read the dialog's
    text first and answer as the user would: a click cannot be undone, and the
    stuck call carries on with whatever the answer means.
    """
    process_id = connection.process_id
    dialogs = open_dialogs(process_id)
    busy = com_thread.busy()
    match action:
        case "list":
            result: dict[str, Any] = {"dialogs": dialogs, "busy": busy}
            if process_id is None:
                result["note"] = (
                    "Not connected yet, so these are all the dialogs on the desktop, "
                    "not only Solid Edge's. Connect before clicking one."
                )
            return result
        case "click":
            if process_id is None:
                return {
                    "error": "Solid Edge's process is not known yet: call "
                    "manage_connection(action='connect') once before answering dialogs."
                }
            if not button.strip():
                return {"error": "Give the caption of the button to press, e.g. button='OK'."}
            if not dialogs:
                return {"error": "Solid Edge has no dialog open.", "busy": busy}
            if hwnd:
                target = next((d for d in dialogs if d["hwnd"] == hwnd), None)
                if target is None:
                    return {
                        "error": f"No Solid Edge dialog has hwnd {hwnd}.",
                        "dialogs": dialogs,
                    }
            elif len(dialogs) > 1:
                return {
                    "error": "Several dialogs are open: say which one with hwnd.",
                    "dialogs": dialogs,
                }
            else:
                target = dialogs[0]
            if not click_dialog_button(target["hwnd"], button):
                return {
                    "error": f"The dialog has no button {button!r}.",
                    "buttons": target["buttons"],
                }
            return {
                "status": "clicked",
                "button": button,
                "dialog": {"title": target["title"], "text": target["text"]},
                "note": (
                    "Call manage_dialog(action='list') to see whether Solid Edge is "
                    "answering again or has raised another dialog."
                ),
            }
        case _:
            return {"error": f"Unknown action: {action}"}


# === solid_edge_process ===

#: Seconds a started Solid Edge gets to answer (13 to 16 s seen, 25 s by COM).
_READY_SECONDS = 120.0


def _is_ready() -> bool:
    """On the COM thread: attached, and it answers a question about its files."""
    if connection.connect(start_if_needed=False).get("status") != "connected":
        return False
    return "error" not in connection.get_info()


def _wait_on_com_thread(step: Any, seconds: float) -> bool:
    """Try ``step`` on the COM thread until it says yes or the time is up."""
    until = time.monotonic() + seconds
    while True:
        try:
            if com_thread.run(step):
                return True
        except (ComBusy, ComCallTimeout):
            pass  # the call that hung on the ended process has not come back yet
        if time.monotonic() >= until:
            return False
        time.sleep(0.5)


def _forget() -> bool:
    connection.forget()
    return True


def solid_edge_process(action: Literal["check", "restart"] = "check") -> dict[str, Any]:
    """Watch or restart Solid Edge's process; answers while Solid Edge does not.

    check: running, window (false after a crash that left the process behind),
    work_seconds (processor time so far: the same number for 30 s during a call
    means frozen, not slow), its open dialogs and the call the server is stuck on.
    restart: ENDS Solid Edge without saving, starts it again and connects.
    Everything open in it is lost back to its last save. For an app that keeps
    Solid Edge running for its users, not for an editing session.
    """
    known = connection.process_id
    match action:
        case "check":
            running = process.solid_edges()
            pid = known if known is not None else next(iter(running), None)
            alive = pid is not None and pid in running
            return {
                "process_id": pid,
                "running": alive,
                "window": alive and pid is not None and process.has_window(pid),
                "work_seconds": process.work_seconds(pid, com_thread.native_id)
                if alive and pid is not None
                else 0.0,
                "dialogs": open_dialogs(pid) if alive else [],
                "busy": com_thread.busy(),
            }
        case "restart":
            begun = time.monotonic()
            ended = []
            for pid in process.solid_edges():
                # Ours, and what a crash left behind. Another one with a window was
                # opened by somebody in the meantime: that one is used.
                if pid == known or not process.has_window(pid):
                    if not process.end(pid):
                        return {"error": f"Solid Edge (process {pid}) could not be ended."}
                    ended.append(pid)
            if not _wait_on_com_thread(_forget, 15.0):
                return {"error": "The step that hung did not come back after Solid Edge ended."}
            started = not process.solid_edges()
            if started:
                process.start()
            if not _wait_on_com_thread(_is_ready, _READY_SECONDS):
                return {
                    "error": f"Solid Edge did not answer within {_READY_SECONDS:g} s of its start.",
                    "dialogs": open_dialogs(None),
                }
            return {
                "status": "restarted",
                "process_id": connection.process_id,
                "started": started,
                "ended": ended,
                "seconds": round(time.monotonic() - begun, 1),
            }
        case _:
            return {"error": f"Unknown action: {action}"}


def register(mcp: Any) -> None:
    """Register connection tools with the MCP server."""
    tags = {"app"}
    # Composite tools
    register_tool(mcp, manage_connection, tags=tags, destructive=True)
    # Answers off the COM thread: it has to work while that thread is stuck.
    register_tool(mcp, manage_dialog, tags=tags, com=False)
    register_tool(mcp, solid_edge_process, tags=tags, com=False, destructive=True)
    register_tool(mcp, app_command, tags=tags)
    register_tool(mcp, app_config, tags=tags)
    # Standalone tools
    register_tool(mcp, convert_by_file_path, tags=tags)
    register_tool(mcp, arrange_windows, tags=tags, idempotent=True)
    register_tool(mcp, get_active_command, tags=tags, read_only=True)
    register_tool(mcp, run_macro, tags=tags)
