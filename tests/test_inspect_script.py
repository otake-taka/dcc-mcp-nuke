from __future__ import annotations

import ast
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "dcc_mcp_nuke"
    / "skills"
    / "nuke-script"
    / "scripts"
    / "inspect_script.py"
)


def test_inspect_script_delegates_all_observation_to_the_shared_owner():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imports = {
        name.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == "dcc_mcp_nuke.observation"
        for name in node.names
    }

    assert imports >= {"ObservationError", "inspect_script"}
