"""Nuke plugin entry point: server lifecycle, menu, and clipboard helpers."""

from __future__ import annotations

import logging
import os
import sys
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

from dcc_mcp_nuke.server import start_server, stop_server

logger = logging.getLogger(__name__)


def is_gui_host(nuke_module=None) -> bool:
    """Exclude Frame Server and other headless Nuke worker processes."""
    if nuke_module is None:
        import nuke as nuke_module
    return bool(nuke_module.env.get("gui"))


def initialize() -> None:
    start_server()


def shutdown() -> None:
    stop_server()


# ── server helpers ────────────────────────────────────────────────────────────


def _server_url() -> str:
    """Return the MCP URL of the running server, or an empty string."""
    import dcc_mcp_nuke.server as server_module

    srv = server_module._server
    if srv is None:
        return ""
    return srv.mcp_url or ""


def _resolve_instance_id() -> Optional[str]:
    """Return the DCC MCP instance UUID from the running server, if available."""
    import dcc_mcp_nuke.server as server_module

    srv = server_module._server
    if srv is None:
        return None
    instance_id = srv.instance_id
    if instance_id:
        return str(instance_id)
    return None


# ── clipboard ─────────────────────────────────────────────────────────────────


def _set_clipboard_text(text: str) -> None:
    """Set the system clipboard text, trying PySide2 then PySide6."""
    for binding in ("PySide2", "PySide6"):
        try:
            mod = __import__(binding)
            app = mod.QtWidgets.QApplication.instance()
            if app is not None:
                app.clipboard().setText(text)
                return
        except Exception:
            continue
    raise RuntimeError("Unable to access system clipboard (no PySide binding available)")


# ── menu actions ──────────────────────────────────────────────────────────────


def _copy_instance_id() -> None:
    """Copy the DCC MCP instance UUID to the system clipboard."""
    import nuke

    instance_id = _resolve_instance_id()
    if not instance_id:
        nuke.message("DCC MCP: Instance ID not available. Is the server running?")
        return
    try:
        _set_clipboard_text(instance_id)
    except RuntimeError as exc:
        nuke.message(str(exc))
        return
    logger.info("DCC MCP: Instance ID copied to clipboard: %s", instance_id)
    nuke.message(f"Instance ID copied to clipboard:\n{instance_id}")


def _show_server_info() -> None:
    """Show server status information in a dialog."""
    import nuke

    instance_id = _resolve_instance_id()
    instance_url = _server_url()
    import dcc_mcp_nuke.server as server_module

    srv = server_module._server
    gateway_url = srv.gateway_url if srv is not None else None

    try:
        nuke_version = str(nuke.env.get("NukeVersionString", "Nuke"))
    except Exception:
        nuke_version = "unknown"

    core_version = "N/A"
    try:
        from dcc_mcp_core import __version__ as public_core_version

        core_version = public_core_version or "N/A"
    except Exception:
        pass

    from dcc_mcp_nuke.__version__ import __version__

    msg = (
        f"Instance UUID: {instance_id or 'N/A'}\n"
        f"DCC: Nuke {nuke_version}\n"
        f"PID: {os.getpid()}\n"
        f"MCP URL: {instance_url or 'N/A'}\n"
        f"Gateway URL: {gateway_url or 'N/A'}\n"
        f"Core Version: {core_version}\n"
        f"Adapter Version: {__version__}\n"
        f"Python: {sys.version.split()[0]}"
    )
    nuke.message(msg)


def _show_about() -> None:
    """Show about dialog with version information."""
    import nuke

    try:
        nuke_version = str(nuke.env.get("NukeVersionString", "Nuke"))
    except Exception:
        nuke_version = "unknown"

    from dcc_mcp_nuke.__version__ import __version__

    msg = (
        f"dcc-mcp-nuke v{__version__}\n"
        f"Nuke {nuke_version}\n"
        f"Python {sys.version.split()[0]}\n\n"
        "DCC MCP — AI-driven DCC automation.\n"
        "https://github.com/dcc-mcp/dcc-mcp-nuke"
    )
    nuke.message(msg)


def _open_openapi_docs() -> None:
    """Open the DCC service OpenAPI docs (Swagger UI) in the default browser."""
    import nuke

    base = _server_url().replace("/mcp", "")
    if not base:
        nuke.message("MCP server is not running.")
        return
    import webbrowser

    webbrowser.open(base + "/docs")


def _open_admin_panel() -> None:
    """Open the gateway admin panel in the default browser."""
    import nuke

    import dcc_mcp_nuke.server as server_module

    srv = server_module._server
    gw = srv.gateway_url if srv is not None else None
    if not gw:
        nuke.message("Gateway is unavailable. Is the server running?")
        return
    import webbrowser

    gateway = urlsplit(gw)
    webbrowser.open(urlunsplit((gateway.scheme, gateway.netloc, "/admin", "", "")))


# ── menu registration ─────────────────────────────────────────────────────────


def install_menu(nuke_module=None) -> None:
    """Install idempotent Nuke menu commands for adapter lifecycle control.

    Unified menu structure (PIP-2794):
      - OpenAPI Docs
      - Admin Panel
      - ---
      - Copy Instance ID
      - Server Info
      - ---
      - Start Server
      - Stop Server
      - ---
      - About DCC MCP
    """
    if nuke_module is None:
        import nuke as nuke_module
    root = nuke_module.menu("Nuke")
    menu = root.findItem("DCC-MCP")
    is_new_menu = menu is None
    if is_new_menu:
        menu = root.addMenu("DCC-MCP")

    # Track registered items to keep idempotency
    existing = set()
    for name in (
        "OpenAPI Docs",
        "Admin Panel",
        "Copy Instance ID",
        "Server Info",
        "Start Server",
        "Stop Server",
        "About DCC MCP",
    ):
        if menu.findItem(name) is not None:
            existing.add(name)

    if "OpenAPI Docs" not in existing:
        menu.addCommand("OpenAPI Docs", _open_openapi_docs)
    if "Admin Panel" not in existing:
        menu.addCommand("Admin Panel", _open_admin_panel)

    if is_new_menu:
        menu.addSeparator()

    if "Copy Instance ID" not in existing:
        menu.addCommand("Copy Instance ID", _copy_instance_id)
    if "Server Info" not in existing:
        menu.addCommand("Server Info", _show_server_info)

    if is_new_menu:
        menu.addSeparator()

    if "Start Server" not in existing:
        menu.addCommand("Start Server", initialize)
    if "Stop Server" not in existing:
        menu.addCommand("Stop Server", shutdown)

    if is_new_menu:
        menu.addSeparator()

    if "About DCC MCP" not in existing:
        menu.addCommand("About DCC MCP", _show_about)
