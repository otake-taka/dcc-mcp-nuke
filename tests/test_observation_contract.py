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


def test_get_knob_has_additive_typed_declaration_and_read_only_contract():
    tools_file = SKILLS / "nuke-node-graph" / "tools.yaml"
    payload = yaml.safe_load(tools_file.read_text(encoding="utf-8"))
    assert len(payload["tools"]) == 1
    declaration = payload["tools"][0]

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
