from __future__ import annotations

import ast
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "src" / "dcc_mcp_nuke" / "skills"


def _imports_from_observation(script: Path):
    tree = ast.parse(script.read_text(encoding="utf-8"))
    return {
        name.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == "dcc_mcp_nuke.observation"
        for name in node.names
    }


def test_observation_skill_scripts_are_thin_adapters_to_the_single_owner():
    assert "inspect_script" in _imports_from_observation(SKILLS / "nuke-script" / "scripts" / "inspect_script.py")
    assert "list_nodes" in _imports_from_observation(SKILLS / "nuke-script" / "scripts" / "list_nodes.py")
    assert "get_knob" in _imports_from_observation(SKILLS / "nuke-node-graph" / "scripts" / "get_knob.py")

    set_knob_script = SKILLS / "nuke-node-graph" / "scripts" / "set_knob.py"
    tree = ast.parse(set_knob_script.read_text(encoding="utf-8"))
    imports = {
        name.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == "dcc_mcp_nuke.mutation"
        for name in node.names
    }
    assert imports == {"set_knob"}


def test_get_knob_has_additive_typed_declaration_and_read_only_contract():
    tools_file = SKILLS / "nuke-node-graph" / "tools.yaml"
    payload = yaml.safe_load(tools_file.read_text(encoding="utf-8"))
    assert {tool["name"] for tool in payload["tools"]} >= {"get_knob", "set_knob"}
    declaration = next(tool for tool in payload["tools"] if tool["name"] == "get_knob")

    assert declaration["name"] == "get_knob"
    assert declaration["input_schema"]["required"] == ["node_name", "knob_name"]
    assert declaration["input_schema"]["additionalProperties"] is False
    assert declaration["read_only"] is True
    assert declaration["destructive"] is False
    assert declaration["idempotent"] is True
    assert declaration["execution"] == "sync"
    assert declaration["affinity"] == "main"
    assert declaration["source_file"] == "scripts/get_knob.py"
    assert declaration["output_schema"]["$ref"] == "#/$defs/skill_response"
    context = declaration["output_schema"]["$defs"]["knob_context"]
    assert set(context["required"]) >= {
        "node",
        "knob",
        "value",
        "value_state",
        "class",
        "visible",
        "enabled",
        "animated",
        "expression",
        "linked",
        "array_size",
        "enum",
    }


def test_set_knob_has_strict_typed_mutation_contract():
    tools_file = SKILLS / "nuke-node-graph" / "tools.yaml"
    payload = yaml.safe_load(tools_file.read_text(encoding="utf-8"))
    declaration = next(tool for tool in payload["tools"] if tool["name"] == "set_knob")

    assert declaration["input_schema"]["required"] == [
        "node_path",
        "knob_name",
        "value",
        "expected_scene_digest",
    ]
    assert declaration["input_schema"]["additionalProperties"] is False
    assert declaration["input_schema"]["properties"]["component_index"] == {
        "type": "integer",
        "minimum": 0,
    }
    expected = declaration["input_schema"]["properties"]["expected_scene_digest"]
    assert expected["required"] == ["version", "algorithm", "value", "state", "omissions"]
    assert expected["additionalProperties"] is False
    assert expected["properties"]["version"]["const"] == "nuke-scene-v1"
    assert expected["properties"]["algorithm"]["const"] == "sha256"
    assert expected["properties"]["state"]["const"] == "available"
    assert expected["properties"]["omissions"]["maxItems"] == 0
    assert declaration["read_only"] is False
    assert declaration["destructive"] is True
    assert declaration["idempotent"] is False
    assert declaration["execution"] == "sync"
    assert declaration["affinity"] == "main"
    assert declaration["source_file"] == "scripts/set_knob.py"

    context = declaration["output_schema"]["$defs"]["mutation_context"]
    assert context["additionalProperties"] is False
    assert set(context["required"]) == {
        "execution_status",
        "effect_verification",
        "before_scene_digest",
        "after_scene_digest",
        "readback",
        "mutation_may_have_completed",
        "retry_safe",
        "error",
    }


def test_set_knob_documentation_limits_scope_and_states_ordering_premise():
    skill = (SKILLS / "nuke-node-graph" / "SKILL.md").read_text(encoding="utf-8")

    assert "Root knob mutation is outside this slice" in skill
    assert "sync/main affinity" in skill
    assert "side-effect-free observation" in skill


def test_create_and_connect_have_strict_typed_main_thread_contracts():
    tools_file = SKILLS / "nuke-node-graph" / "tools.yaml"
    declarations = {tool["name"]: tool for tool in yaml.safe_load(tools_file.read_text(encoding="utf-8"))["tools"]}

    create = declarations["create_node"]
    assert create["input_schema"]["required"] == [
        "node_class",
        "node_name",
        "parent_path",
        "expected_scene_digest",
    ]
    assert create["input_schema"]["additionalProperties"] is False
    assert create["input_schema"]["properties"]["node_class"]["minLength"] == 1
    assert create["input_schema"]["properties"]["node_name"]["pattern"] == "^[^.]+$"

    connect = declarations["connect_input"]
    assert connect["input_schema"]["required"] == [
        "destination_path",
        "input_index",
        "source_path",
        "expected_scene_digest",
    ]
    assert connect["input_schema"]["additionalProperties"] is False
    assert connect["input_schema"]["properties"]["input_index"] == {
        "type": "integer",
        "minimum": 0,
    }
    assert connect["input_schema"]["properties"]["source_path"]["type"] == ["string", "null"]

    for declaration in (create, connect):
        expected = declaration["input_schema"]["properties"]["expected_scene_digest"]
        assert expected["properties"]["version"]["const"] == "nuke-scene-v1"
        assert expected["properties"]["state"]["const"] == "available"
        assert expected["properties"]["omissions"]["maxItems"] == 0
        assert declaration["read_only"] is False
        assert declaration["destructive"] is True
        assert declaration["idempotent"] is False
        assert declaration["execution"] == "sync"
        assert declaration["affinity"] == "main"


def test_delete_node_has_exact_identity_gate_and_destructive_main_thread_contract():
    tools_file = SKILLS / "nuke-node-graph" / "tools.yaml"
    declarations = {tool["name"]: tool for tool in yaml.safe_load(tools_file.read_text(encoding="utf-8"))["tools"]}
    declaration = declarations["delete_node"]

    assert declaration["input_schema"]["required"] == [
        "node_path",
        "expected_node_identity",
        "expected_scene_digest",
    ]
    assert declaration["input_schema"]["additionalProperties"] is False
    identity = declaration["input_schema"]["properties"]["expected_node_identity"]
    assert identity["required"] == ["name", "full_name", "class"]
    assert identity["additionalProperties"] is False
    assert declaration["read_only"] is False
    assert declaration["destructive"] is True
    assert declaration["idempotent"] is False
    assert declaration["execution"] == "sync"
    assert declaration["affinity"] == "main"
    assert declaration["source_file"] == "scripts/delete_node.py"

    skill = (SKILLS / "nuke-node-graph" / "SKILL.md").read_text(encoding="utf-8")
    assert "expected node identity" in skill
    assert "Root deletion is outside this slice" in skill
    assert "same path" in skill
