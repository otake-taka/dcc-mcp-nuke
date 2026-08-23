from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from dcc_mcp_core import DccServerOptions, HostExecutionBridge
from dcc_mcp_core.server_base import DccServerBase

from dcc_mcp_nuke.__version__ import __version__
from dcc_mcp_nuke.dispatcher import NukeDispatcher
from dcc_mcp_nuke.scripting import configure_scripting_for_process

DEFAULT_PORT = 0
SERVER_NAME = "dcc-mcp-nuke"
SCRIPTING_ENABLED_ENV = "DCC_MCP_NUKE_SCRIPTING_ENABLED"
_server: Optional["NukeMcpServer"] = None


def _resolve_scripting_enabled(explicit: Optional[bool]) -> bool:
    if explicit is not None:
        if not isinstance(explicit, bool):
            raise TypeError("scripting_enabled must be a bool or None")
        return explicit
    configured = os.environ.get(SCRIPTING_ENABLED_ENV)
    if configured is None:
        return False
    if configured == "true":
        return True
    if configured == "false":
        return False
    raise ValueError(f"{SCRIPTING_ENABLED_ENV} must be exactly true or false")


class NukeMcpServer(DccServerBase):
    def __init__(self, port: Optional[int] = None, *, scripting_enabled: Optional[bool] = None) -> None:
        resolved_scripting_enabled = _resolve_scripting_enabled(scripting_enabled)
        self._host_dispatcher = NukeDispatcher()
        self._host_dispatcher.start()
        options = DccServerOptions.from_env(
            "nuke",
            Path(__file__).resolve().parent / "skills",
            port=port,
            server_name=SERVER_NAME,
            server_version=__version__,
            execution_bridge=HostExecutionBridge(
                dispatcher=self._host_dispatcher,
                host_dispatcher=self._host_dispatcher.host_dispatcher,
                default_thread_affinity="main",
            ),
        )
        try:
            super().__init__(options=options)
            configure_scripting_for_process(enabled=resolved_scripting_enabled, approved_roots=[])
        except Exception:
            configure_scripting_for_process(enabled=False, approved_roots=[])
            self._host_dispatcher.stop()
            raise

    def stop(self) -> None:
        """Stop HTTP serving before detaching the Nuke UI queue pump."""
        try:
            super().stop()
        finally:
            configure_scripting_for_process(enabled=False, approved_roots=[])
            self._host_dispatcher.stop()

    def _version_string(self) -> str:
        try:
            import nuke

            return str(nuke.env.get("NukeVersionString", "Nuke"))
        except Exception:
            return "Nuke"


def start_server(port: Optional[int] = None, *, scripting_enabled: Optional[bool] = None) -> NukeMcpServer:
    global _server
    if _server is None or not _server.is_running:
        if scripting_enabled is None:
            _server = NukeMcpServer(port)
        else:
            _server = NukeMcpServer(port, scripting_enabled=scripting_enabled)
        try:
            _server.register_builtin_actions()
            _server.start()
        except Exception:
            _server.stop()
            _server = None
            raise
    return _server


def stop_server() -> None:
    global _server
    if _server is not None:
        _server.stop()
        _server = None
