from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

from dcc_mcp_nuke.observation import ObservationError

ROOT = Path(__file__).resolve().parents[1]


def _load_adapter(relative_path: str):
    path = ROOT / "src" / "dcc_mcp_nuke" / "skills" / relative_path
    spec = importlib.util.spec_from_file_location("adapter_{}".format(path.stem), path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_inspect_script_adapter_returns_shared_observation_context(monkeypatch):
    module = _load_adapter("nuke-script/scripts/inspect_script.py")
    fake_nuke = ModuleType("nuke")
    monkeypatch.setitem(sys.modules, "nuke", fake_nuke)
    payload = {
        "path": "",
        "first_frame": 1,
        "last_frame": 100,
        "selected_nodes": [],
        "observation_digest": {"version": "nuke-observation-v1", "algorithm": "sha256", "value": "a" * 64},
    }
    module.inspect_script = MagicMock(return_value=payload)

    result = module.main.__wrapped__()

    module.inspect_script.assert_called_once_with(fake_nuke)
    assert result["success"] is True
    assert result["context"] == payload


def test_list_nodes_adapter_preserves_structured_limit_failure(monkeypatch):
    module = _load_adapter("nuke-script/scripts/list_nodes.py")
    fake_nuke = ModuleType("nuke")
    monkeypatch.setitem(sys.modules, "nuke", fake_nuke)
    module.list_nodes = MagicMock(
        side_effect=ObservationError(
            "observation_limit_exceeded",
            "recursive node count exceeds the observation bound",
            bound=10_000,
            observed_at_least=10_001,
        )
    )

    result = module.main.__wrapped__()

    assert result["success"] is False
    assert result["error"] == "recursive node count exceeds the observation bound"
    assert result["context"] == {
        "code": "observation_limit_exceeded",
        "bound": 10_000,
        "observed_at_least": 10_001,
    }


def test_get_knob_adapter_preserves_structured_resolution_failure(monkeypatch):
    module = _load_adapter("nuke-node-graph/scripts/get_knob.py")
    fake_nuke = ModuleType("nuke")
    monkeypatch.setitem(sys.modules, "nuke", fake_nuke)
    module.get_knob = MagicMock(
        side_effect=ObservationError(
            "ambiguous_node",
            "local node name is ambiguous",
            matches=["Left.Grade1", "Right.Grade1"],
        )
    )

    result = module.main.__wrapped__("Grade1", "gain")

    module.get_knob.assert_called_once_with(fake_nuke, "Grade1", "gain")
    assert result["success"] is False
    assert result["context"] == {
        "code": "ambiguous_node",
        "matches": ["Left.Grade1", "Right.Grade1"],
    }
