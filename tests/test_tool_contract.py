from __future__ import annotations

import ast
import hashlib
import importlib.util
import inspect
import json
import re
from pathlib import Path

import pytest
import yaml
from dcc_mcp_core import create_skill_server
from dcc_mcp_core.skill import skill_error, skill_success

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "src" / "dcc_mcp_nuke" / "skills"
GOLDEN = ROOT / "tests" / "fixtures" / "nuke_v0_13_2_tool_contract.json"


def _schema_digest(schema):
    encoded = json.dumps(schema, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _index_unique(records, *, id_key, label):
    indexed = {}
    for record in records:
        tool_id = record[id_key]
        assert tool_id not in indexed, f"duplicate {label}: {tool_id}"
        indexed[tool_id] = record
    return indexed


def _assert_golden_subset(golden, current):
    missing = set(golden) - set(current)
    assert not missing, f"v0.13.2 tools missing from current declarations: {sorted(missing)}"
    for tool_id, contract in golden.items():
        assert current[tool_id] == contract


def _declared_tools():
    declarations = []
    for tools_file in sorted(SKILLS.glob("*/tools.yaml")):
        skill_name = tools_file.parent.name
        payload = yaml.safe_load(tools_file.read_text(encoding="utf-8"))
        for tool in payload["tools"]:
            tool_id = f"{skill_name.replace('-', '_')}__{tool['name']}"
            declarations.append(
                {
                    "id": tool_id,
                    "description": tool["description"],
                    "input_schema_sha256": _schema_digest(tool["input_schema"]),
                    "output_schema": tool.get("output_schema"),
                    "handler": str((tools_file.parent / tool["source_file"]).relative_to(ROOT)),
                    "handler_async": False,
                    "read_only": tool["read_only"],
                    "destructive": tool["destructive"],
                    "idempotent": tool["idempotent"],
                    "execution": tool["execution"],
                    "affinity": tool["affinity"],
                    "timeout_hint_secs": tool["timeout_hint_secs"],
                }
            )
    return _index_unique(declarations, id_key="id", label="declaration tool ID")


def _load_handler(path: Path):
    spec = importlib.util.spec_from_file_location(f"contract_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module.main


def test_v0_13_2_declarations_and_handler_entrypoints_match_golden():
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    declarations = _declared_tools()

    assert len(golden["tools"]) == 14
    _assert_golden_subset(golden["tools"], declarations)

    for contract in declarations.values():
        handler_path = ROOT / contract["handler"]
        handler = _load_handler(handler_path)
        tree = ast.parse(handler_path.read_text(encoding="utf-8"))
        main_node = next(
            node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "main"
        )

        assert callable(handler)
        assert hasattr(handler, "__wrapped__")
        assert inspect.iscoroutinefunction(handler) is contract["handler_async"]
        assert isinstance(main_node, ast.FunctionDef)
        assert any(
            isinstance(decorator, ast.Name) and decorator.id == "skill_entry" for decorator in main_node.decorator_list
        )

    actual_success = skill_success("Completed contract probe", prompt="Continue", item_count=2)
    actual_error = skill_error(
        "Contract probe failed",
        "invalid probe",
        prompt="Correct the probe",
        possible_solutions=["Use a valid probe"],
        field="name",
    )
    expected_success = golden["response_envelopes"]["success"]
    expected_error = golden["response_envelopes"]["error"]

    assert actual_success == expected_success
    assert actual_error == expected_error
    assert {key: type(value) for key, value in actual_success.items()} == {
        key: type(value) for key, value in expected_success.items()
    }
    assert {key: type(value) for key, value in actual_error.items()} == {
        key: type(value) for key, value in expected_error.items()
    }


def test_core_registration_matches_declarations_and_has_handlers():
    declarations = _declared_tools()
    server = create_skill_server("nuke", extra_paths=[str(SKILLS)], accumulated=False)
    server.set_in_process_executor(lambda *_args, **_kwargs: {})

    for skill_name in sorted(path.name for path in SKILLS.iterdir() if path.is_dir()):
        server.load_skill(skill_name)

    registered = _index_unique(server.registry.list_actions("nuke"), id_key="name", label="registered tool ID")
    assert set(registered) == set(declarations)
    for tool_id, declaration in declarations.items():
        action = registered[tool_id]
        tools_file = SKILLS / action["skill_name"] / "tools.yaml"
        source_tool = next(
            tool
            for tool in yaml.safe_load(tools_file.read_text(encoding="utf-8"))["tools"]
            if tool["name"] == tool_id.split("__", 1)[1]
        )

        assert server.has_handler(tool_id)
        assert action["description"] == source_tool["description"]
        assert action["input_schema"] == source_tool["input_schema"]
        assert action["output_schema"] == source_tool.get("output_schema")
        assert Path(action["source_file"]).resolve() == (ROOT / declaration["handler"]).resolve()
        assert action["execution"] == declaration["execution"]
        assert action["thread_affinity"] == declaration["affinity"]
        assert action["enforce_thread_affinity"] is True
        assert action["timeout_hint_secs"] == declaration["timeout_hint_secs"]


def test_adapter_and_plugin_entrypoints_match_golden():
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    server_source = (ROOT / "src" / "dcc_mcp_nuke" / "server.py").read_text(encoding="utf-8")

    assert re.search(r'^nuke = "([^"]+)"$', pyproject, re.MULTILINE).group(1) == golden["adapter_entrypoint"]
    assert 'default_thread_affinity="main"' in server_source
    for relative_path in golden["plugin_entrypoints"]:
        assert (ROOT / relative_path).is_file()


def test_nuke_server_wires_bundled_skills_to_the_main_thread(monkeypatch):
    import dcc_mcp_nuke.server as server_module

    captured = {}

    class FakeDispatcher:
        host_dispatcher = object()

        def start(self):
            captured["dispatcher_started"] = True

        def stop(self):
            captured["dispatcher_stopped"] = True

    class FakeOptions:
        @staticmethod
        def from_env(dcc_name, builtin_skills_dir, **kwargs):
            captured.update(dcc_name=dcc_name, builtin_skills_dir=builtin_skills_dir, **kwargs)
            return object()

    monkeypatch.setattr(server_module, "NukeDispatcher", FakeDispatcher)
    monkeypatch.setattr(server_module, "DccServerOptions", FakeOptions)
    monkeypatch.setattr(
        server_module.DccServerBase, "__init__", lambda _self, options: captured.update(options=options)
    )

    server_module.NukeMcpServer()

    bridge = captured["execution_bridge"]
    assert captured["dispatcher_started"] is True
    assert captured["dcc_name"] == "nuke"
    assert captured["builtin_skills_dir"] == SKILLS
    assert bridge.dispatcher is not None
    assert bridge.host_dispatcher is FakeDispatcher.host_dispatcher
    assert bridge.default_thread_affinity == "main"


def test_production_start_registers_actions_once_before_start(monkeypatch):
    import dcc_mcp_nuke.server as server_module

    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    events = []

    class FakeServer:
        is_running = False

        def __init__(self, _port):
            pass

        def register_builtin_actions(self):
            events.append("register_builtin_actions")

        def start(self):
            events.append("start")
            self.is_running = True

        def stop(self):
            events.append("stop")
            self.is_running = False

    monkeypatch.setattr(server_module, "_server", None)
    monkeypatch.setattr(server_module, "NukeMcpServer", FakeServer)

    first = server_module.start_server()
    second = server_module.start_server()

    assert first is second
    assert events == golden["server_start_sequence"]
    assert events.count("register_builtin_actions") == 1


def test_v0_13_2_golden_allows_future_tools_without_rewriting_history():
    frozen = {"v0_tool": {"id": "v0_tool"}}
    current = {**frozen, "future_tool": {"id": "future_tool"}}

    _assert_golden_subset(frozen, current)


@pytest.mark.parametrize(
    ("id_key", "label"),
    [("id", "declaration tool ID"), ("name", "registered tool ID")],
)
def test_duplicate_tool_ids_are_rejected_before_indexing(id_key, label):
    records = [{id_key: "duplicate"}, {id_key: "duplicate"}]

    with pytest.raises(AssertionError, match=f"duplicate {label}: duplicate"):
        _index_unique(records, id_key=id_key, label=label)
