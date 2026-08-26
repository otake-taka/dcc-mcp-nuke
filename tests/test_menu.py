import runpy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import dcc_mcp_nuke.plugin as plugin
from dcc_mcp_nuke.plugin import install_menu

MENU_ENTRY = Path(plugin.__file__).with_name("nuke_plugin") / "menu.py"


class Menu:
    def __init__(self):
        self.items = {}
        self.separator_count = 0

    def findItem(self, name):
        return self.items.get(name)

    def addMenu(self, name):
        menu = Menu()
        self.items[name] = menu
        return menu

    def addCommand(self, name, callback):
        self.items[name] = callback

    def addSeparator(self):
        self.separator_count += 1


class Nuke:
    def __init__(self):
        self.root = Menu()

    def menu(self, name):
        assert name == "Nuke"
        return self.root


class RunningServer:
    def __init__(self, *, mcp_url=None, gateway_url=None, instance_id=None):
        self.mcp_url = mcp_url
        self.gateway_url = gateway_url
        self.instance_id = instance_id

    @property
    def _handle(self):
        raise AssertionError("plugin must not access the private _handle")

    @property
    def _server(self):
        raise AssertionError("plugin must not access the private nested _server")


class ActionNuke(Nuke):
    def __init__(self):
        super().__init__()
        self.env = {"NukeVersionString": "15.0v1"}
        self.messages = []

    def message(self, text):
        self.messages.append(text)


def test_install_menu_is_idempotent():
    nuke = Nuke()

    install_menu(nuke)
    menu = nuke.root.items["DCC-MCP"]
    assert menu.separator_count == 3

    install_menu(nuke)

    expected = {
        "OpenAPI Docs",
        "Admin Panel",
        "Copy Instance ID",
        "Server Info",
        "Start Server",
        "Stop Server",
        "About DCC MCP",
    }
    assert set(menu.items) == expected
    assert menu.separator_count == 3


def test_install_menu_recovers_missing_commands_without_adding_separators():
    nuke = Nuke()
    menu = nuke.root.addMenu("DCC-MCP")
    menu.addSeparator()
    menu.addSeparator()
    menu.addSeparator()
    existing_openapi = Mock()
    menu.addCommand("OpenAPI Docs", existing_openapi)

    install_menu(nuke)

    assert menu.items["OpenAPI Docs"] is existing_openapi
    assert set(menu.items) == {
        "OpenAPI Docs",
        "Admin Panel",
        "Copy Instance ID",
        "Server Info",
        "Start Server",
        "Stop Server",
        "About DCC MCP",
    }
    assert menu.separator_count == 3


def test_menu_entry_only_runs_in_gui_hosts(monkeypatch):
    install = Mock()
    monkeypatch.setattr(plugin, "is_gui_host", lambda: False)
    monkeypatch.setattr(plugin, "install_menu", install)

    runpy.run_path(str(MENU_ENTRY))

    install.assert_not_called()


def test_menu_entry_does_not_block_startup_on_registration_failure(monkeypatch, caplog):
    monkeypatch.setattr(plugin, "is_gui_host", lambda: True)
    monkeypatch.setattr(plugin, "install_menu", Mock(side_effect=RuntimeError("menu unavailable")))

    runpy.run_path(str(MENU_ENTRY))

    assert "Failed to install DCC-MCP menu" in caplog.text


def test_server_helpers_use_only_public_running_server_properties(monkeypatch):
    server = RunningServer(
        mcp_url="http://127.0.0.1:8765/mcp",
        gateway_url="http://127.0.0.1:19876/mcp",
        instance_id="instance-123",
    )
    monkeypatch.setattr("dcc_mcp_nuke.server._server", server)

    assert plugin._server_url() == "http://127.0.0.1:8765/mcp"
    assert plugin._resolve_instance_id() == "instance-123"


def test_server_helpers_use_installed_core_public_properties(monkeypatch):
    from dcc_mcp_core.server_base import DccServerBase

    class Handle:
        instance_id = "core-instance-123"

        def mcp_url(self):
            return "http://127.0.0.1:8765/mcp"

    server = object.__new__(DccServerBase)
    server._handle = Handle()
    monkeypatch.setattr("dcc_mcp_nuke.server._server", server)

    assert plugin._server_url() == "http://127.0.0.1:8765/mcp"
    assert plugin._resolve_instance_id() == "core-instance-123"


def test_admin_panel_uses_installed_core_public_gateway_url(monkeypatch):
    from dcc_mcp_core.server_base import DccServerBase

    class Handle:
        is_gateway = True

    server = object.__new__(DccServerBase)
    server._handle = Handle()
    server._config = SimpleNamespace(gateway_port=19876)
    monkeypatch.setattr("dcc_mcp_nuke.server._server", server)
    monkeypatch.setenv("DCC_MCP_GATEWAY_PORT", "12345")
    monkeypatch.setitem(sys.modules, "nuke", ActionNuke())
    browser = Mock()
    monkeypatch.setitem(sys.modules, "webbrowser", browser)

    plugin._open_admin_panel()

    browser.open.assert_called_once_with("http://127.0.0.1:19876/admin")


def test_public_none_values_leave_urls_and_instance_id_unavailable(monkeypatch):
    server = RunningServer()
    monkeypatch.setattr("dcc_mcp_nuke.server._server", server)
    monkeypatch.setenv("DCC_MCP_GATEWAY_PORT", "9765")
    nuke = ActionNuke()
    monkeypatch.setitem(sys.modules, "nuke", nuke)
    browser = Mock()
    monkeypatch.setitem(sys.modules, "webbrowser", browser)

    assert plugin._server_url() == ""
    assert plugin._resolve_instance_id() is None
    plugin._open_openapi_docs()
    plugin._open_admin_panel()

    assert nuke.messages == [
        "MCP server is not running.",
        "Gateway is unavailable. Is the server running?",
    ]
    browser.open.assert_not_called()


def test_openapi_docs_and_admin_panel_use_public_urls(monkeypatch):
    server = RunningServer(
        mcp_url="http://127.0.0.1:8765/mcp",
        gateway_url="http://127.0.0.1:19876/mcp?ignored=true#ignored",
    )
    monkeypatch.setattr("dcc_mcp_nuke.server._server", server)
    monkeypatch.setenv("DCC_MCP_GATEWAY_PORT", "12345")
    monkeypatch.setitem(sys.modules, "nuke", ActionNuke())
    browser = Mock()
    monkeypatch.setitem(sys.modules, "webbrowser", browser)

    plugin._open_openapi_docs()
    plugin._open_admin_panel()

    assert browser.open.call_args_list == [
        (("http://127.0.0.1:8765/docs",), {}),
        (("http://127.0.0.1:19876/admin",), {}),
    ]


def test_server_info_uses_public_core_version_and_gateway_url(monkeypatch):
    import dcc_mcp_core

    server = RunningServer(
        mcp_url="http://127.0.0.1:8765/mcp",
        gateway_url="http://127.0.0.1:19876/mcp",
        instance_id="instance-123",
    )
    monkeypatch.setattr("dcc_mcp_nuke.server._server", server)
    monkeypatch.setattr(dcc_mcp_core, "__version__", "core-public-sentinel")
    monkeypatch.setitem(sys.modules, "dcc_mcp_core.server_base", ModuleType("dcc_mcp_core.server_base"))
    nuke = ActionNuke()
    monkeypatch.setitem(sys.modules, "nuke", nuke)

    plugin._show_server_info()

    assert "Core Version: core-public-sentinel" in nuke.messages[0]
    assert "Gateway URL: http://127.0.0.1:19876/mcp" in nuke.messages[0]
    assert "_package_version" not in Path(plugin.__file__).read_text()


def test_server_info_displays_na_when_public_core_version_is_empty(monkeypatch):
    import dcc_mcp_core

    monkeypatch.setattr("dcc_mcp_nuke.server._server", RunningServer(gateway_url="http://127.0.0.1:19876/mcp"))
    monkeypatch.setattr(dcc_mcp_core, "__version__", "")
    nuke = ActionNuke()
    monkeypatch.setitem(sys.modules, "nuke", nuke)

    plugin._show_server_info()

    assert "Core Version: N/A" in nuke.messages[0]


def test_server_info_displays_na_when_public_core_version_is_unavailable(monkeypatch):
    import dcc_mcp_core

    monkeypatch.delattr(dcc_mcp_core, "__version__", raising=False)
    original_getattr = dcc_mcp_core.__getattr__

    def reject_core_version(name):
        if name == "__version__":
            raise AttributeError(name)
        return original_getattr(name)

    monkeypatch.setattr(dcc_mcp_core, "__getattr__", reject_core_version)
    monkeypatch.setattr("dcc_mcp_nuke.server._server", RunningServer(gateway_url="http://127.0.0.1:19876/mcp"))
    nuke = ActionNuke()
    monkeypatch.setitem(sys.modules, "nuke", nuke)

    plugin._show_server_info()

    assert "Core Version: N/A" in nuke.messages[0]
