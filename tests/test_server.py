from __future__ import annotations

from typing import Optional

import pytest


@pytest.mark.parametrize(("requested_port", "expected_port"), [(None, None), (0, 0)])
def test_start_server_delegates_port_resolution_to_core(
    monkeypatch: pytest.MonkeyPatch,
    requested_port: Optional[int],
    expected_port: Optional[int],
) -> None:
    import dcc_mcp_nuke.server as server_module

    captured = {}
    events = []

    class FakeServer:
        is_running = False

        def __init__(self, port: Optional[int]) -> None:
            captured["port"] = port

        def register_builtin_actions(self) -> None:
            events.append("discover")

        def load_skill(self, name: str) -> bool:
            events.append(f"load:{name}")
            return True

        def start(self) -> None:
            events.append("start")
            self.is_running = True

        def stop(self) -> None:
            self.is_running = False

    monkeypatch.setenv("DCC_MCP_NUKE_PORT", "18765")
    monkeypatch.setattr(server_module, "_server", None)
    monkeypatch.setattr(server_module, "NukeMcpServer", FakeServer)

    result = server_module.start_server(port=requested_port)

    assert result.is_running
    assert captured["port"] == expected_port
    assert events == ["discover", "load:nuke-diagnostics", "start"]


def test_start_server_load_failure_stops_and_clears_the_singleton(monkeypatch: pytest.MonkeyPatch) -> None:
    import dcc_mcp_nuke.server as server_module

    events = []

    class FakeServer:
        is_running = False

        def __init__(self, port: Optional[int]) -> None:
            pass

        def register_builtin_actions(self) -> None:
            events.append("discover")

        def load_skill(self, name: str) -> bool:
            events.append(f"load:{name}")
            return False

        def start(self) -> None:
            events.append("start")

        def stop(self) -> None:
            events.append("stop")

    monkeypatch.setattr(server_module, "_server", None)
    monkeypatch.setattr(server_module, "NukeMcpServer", FakeServer)

    with pytest.raises(RuntimeError, match="nuke-diagnostics"):
        server_module.start_server()

    assert events == ["discover", "load:nuke-diagnostics", "stop"]
    assert server_module._server is None


def test_nuke_server_registers_the_exact_adapter_version_with_core(monkeypatch: pytest.MonkeyPatch) -> None:
    import dcc_mcp_nuke.server as server_module
    from dcc_mcp_nuke.dispatcher import NukeDispatcher

    captured = {}
    options = object()

    monkeypatch.setattr(NukeDispatcher, "start", lambda _self: None)
    monkeypatch.setattr(NukeDispatcher, "stop", lambda _self: None)
    monkeypatch.setattr(
        server_module.DccServerOptions,
        "from_env",
        lambda *args, **kwargs: captured.update(args=args, kwargs=kwargs) or options,
    )
    monkeypatch.setattr(server_module.DccServerBase, "__init__", lambda _self, *, options: None)

    server_module.NukeMcpServer(port=0)

    assert captured["args"][0] == "nuke"
    assert captured["kwargs"]["server_version"] == server_module.__version__
    assert captured["kwargs"]["adapter_version"] == server_module.__version__


def test_start_server_makes_diagnostics_ping_callable_through_core_before_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import dcc_mcp_nuke.server as server_module
    from dcc_mcp_nuke.dispatcher import NukeDispatcher

    monkeypatch.setattr(NukeDispatcher, "start", lambda _self: None)
    monkeypatch.setattr(NukeDispatcher, "stop", lambda _self: None)
    monkeypatch.setattr(server_module, "_server", None)

    def start_without_http(self) -> None:
        ping = next(action for action in self.list_actions("nuke") if action["name"] == "nuke_diagnostics__ping")
        assert ping["skill_name"] == "nuke-diagnostics"
        assert ping["enabled"] is True
        assert ping["execution"] == "sync"

    monkeypatch.setattr(server_module.NukeMcpServer, "start", start_without_http)

    try:
        server_module.start_server(port=0)
    finally:
        server_module.stop_server()
