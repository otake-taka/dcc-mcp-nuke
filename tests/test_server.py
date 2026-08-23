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

    class FakeServer:
        is_running = False

        def __init__(self, port: Optional[int], *, scripting_enabled: Optional[bool] = None) -> None:
            captured["port"] = port
            captured["scripting_enabled"] = scripting_enabled

        def register_builtin_actions(self) -> None:
            pass

        def start(self) -> None:
            self.is_running = True

        def stop(self) -> None:
            self.is_running = False

    monkeypatch.setenv("DCC_MCP_NUKE_PORT", "18765")
    monkeypatch.setattr(server_module, "_server", None)
    monkeypatch.setattr(server_module, "NukeMcpServer", FakeServer)

    result = server_module.start_server(port=requested_port)

    assert result.is_running
    assert captured["port"] == expected_port
    assert captured["scripting_enabled"] is None


def test_start_server_passes_explicit_process_local_scripting_option(monkeypatch: pytest.MonkeyPatch) -> None:
    import dcc_mcp_nuke.server as server_module

    captured = {}

    class FakeServer:
        is_running = False

        def __init__(self, port, *, scripting_enabled=None):
            captured.update(port=port, scripting_enabled=scripting_enabled)

        def register_builtin_actions(self):
            pass

        def start(self):
            self.is_running = True

        def stop(self):
            self.is_running = False

    monkeypatch.setattr(server_module, "_server", None)
    monkeypatch.setattr(server_module, "NukeMcpServer", FakeServer)

    server_module.start_server(scripting_enabled=True)

    assert captured == {"port": None, "scripting_enabled": True}


@pytest.mark.parametrize(
    ("environment_value", "explicit_value", "expected"),
    [(None, None, False), ("true", None, True), ("false", None, False), ("false", True, True)],
)
def test_nuke_server_configures_operational_scripting_gate_without_duplicate_roots(
    monkeypatch: pytest.MonkeyPatch,
    environment_value: Optional[str],
    explicit_value: Optional[bool],
    expected: bool,
) -> None:
    import dcc_mcp_nuke.server as server_module

    captured = {}

    class FakeDispatcher:
        host_dispatcher = object()

        def start(self):
            pass

        def stop(self):
            pass

    class FakeOptions:
        @staticmethod
        def from_env(*_args, **_kwargs):
            return object()

    if environment_value is None:
        monkeypatch.delenv("DCC_MCP_NUKE_SCRIPTING_ENABLED", raising=False)
    else:
        monkeypatch.setenv("DCC_MCP_NUKE_SCRIPTING_ENABLED", environment_value)
    monkeypatch.setattr(server_module, "NukeDispatcher", FakeDispatcher)
    monkeypatch.setattr(server_module, "DccServerOptions", FakeOptions)
    monkeypatch.setattr(server_module.DccServerBase, "__init__", lambda _self, options: None)
    monkeypatch.setattr(
        server_module,
        "configure_scripting_for_process",
        lambda **kwargs: captured.update(kwargs),
    )

    server_module.NukeMcpServer(scripting_enabled=explicit_value)

    assert captured == {"enabled": expected, "approved_roots": []}


def test_nuke_server_rejects_noncanonical_scripting_environment_value(monkeypatch: pytest.MonkeyPatch) -> None:
    import dcc_mcp_nuke.server as server_module

    class FailIfStartedDispatcher:
        def __init__(self):
            pytest.fail("invalid environment must be rejected before dispatcher startup")

    monkeypatch.setenv("DCC_MCP_NUKE_SCRIPTING_ENABLED", "1")
    monkeypatch.setattr(server_module, "NukeDispatcher", FailIfStartedDispatcher)

    with pytest.raises(ValueError, match="DCC_MCP_NUKE_SCRIPTING_ENABLED must be exactly true or false"):
        server_module.NukeMcpServer()
