from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import pytest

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


def _mutation_result(status="completed", effect="verified", error=None):
    return {
        "execution_status": status,
        "effect_verification": effect,
        "before_scene_digest": None,
        "after_scene_digest": None,
        "readback": None,
        "mutation_may_have_completed": status != "rejected",
        "retry_safe": status == "rejected",
        "error": error,
    }


def test_set_knob_adapter_returns_outer_success_only_for_completed_verified(monkeypatch):
    module = _load_adapter("nuke-node-graph/scripts/set_knob.py")
    fake_nuke = ModuleType("nuke")
    monkeypatch.setitem(sys.modules, "nuke", fake_nuke)
    payload = _mutation_result()
    module.set_knob = MagicMock(return_value=payload)
    expected_digest = {
        "version": "nuke-scene-v1",
        "algorithm": "sha256",
        "value": "a" * 64,
        "state": "available",
        "omissions": [],
    }

    result = module.main.__wrapped__(
        "Group.Grade1",
        "gain",
        2.0,
        expected_digest,
        component_index=1,
        request_id="caller metadata",
    )

    module.set_knob.assert_called_once_with(
        fake_nuke,
        node_path="Group.Grade1",
        knob_name="gain",
        value=2.0,
        expected_scene_digest=expected_digest,
        component_index=1,
    )
    assert result["success"] is True
    assert result["context"] == payload
    assert "caller metadata" not in str(result)


@pytest.mark.parametrize(
    ("status", "effect"),
    [
        ("rejected", "ambiguous"),
        ("completed", "mismatch"),
        ("completed", "ambiguous"),
        ("failed", "verified"),
        ("failed", "mismatch"),
        ("failed", "ambiguous"),
    ],
)
def test_set_knob_adapter_preserves_non_verified_outcomes_as_outer_error(monkeypatch, status, effect):
    module = _load_adapter("nuke-node-graph/scripts/set_knob.py")
    fake_nuke = ModuleType("nuke")
    monkeypatch.setitem(sys.modules, "nuke", fake_nuke)
    error = {"phase": "mutation", "code": "probe", "details": {}}
    payload = _mutation_result(status, effect, error)
    module.set_knob = MagicMock(return_value=payload)

    result = module.main.__wrapped__("Node", "gain", 2.0, {})

    assert result["success"] is False
    assert result["context"] == payload


def test_create_node_adapter_passes_typed_identity_and_returns_verified_success(monkeypatch):
    module = _load_adapter("nuke-node-graph/scripts/create_node.py")
    fake_nuke = ModuleType("nuke")
    monkeypatch.setitem(sys.modules, "nuke", fake_nuke)
    payload = _mutation_result()
    module.create_node = MagicMock(return_value=payload)
    expected_digest = {
        "version": "nuke-scene-v1",
        "algorithm": "sha256",
        "value": "a" * 64,
        "state": "available",
        "omissions": [],
    }

    result = module.main.__wrapped__("VendorNode", "Beauty", "Comp", expected_digest, ignored="metadata")

    module.create_node.assert_called_once_with(
        fake_nuke,
        node_class="VendorNode",
        node_name="Beauty",
        parent_path="Comp",
        expected_scene_digest=expected_digest,
    )
    assert result["success"] is True
    assert result["context"] == payload
    assert "metadata" not in str(result)


def test_connect_input_adapter_passes_null_source_as_typed_disconnect(monkeypatch):
    module = _load_adapter("nuke-node-graph/scripts/connect_input.py")
    fake_nuke = ModuleType("nuke")
    monkeypatch.setitem(sys.modules, "nuke", fake_nuke)
    payload = _mutation_result()
    module.connect_input = MagicMock(return_value=payload)
    expected_digest = {
        "version": "nuke-scene-v1",
        "algorithm": "sha256",
        "value": "a" * 64,
        "state": "available",
        "omissions": [],
    }

    result = module.main.__wrapped__("Comp.Merge1", 1, None, expected_digest)

    module.connect_input.assert_called_once_with(
        fake_nuke,
        destination_path="Comp.Merge1",
        input_index=1,
        source_path=None,
        expected_scene_digest=expected_digest,
    )
    assert result["success"] is True
    assert result["message"] == "Disconnected and verified Nuke input"


def test_connect_input_adapter_reports_connected_success_for_non_null_source(monkeypatch):
    module = _load_adapter("nuke-node-graph/scripts/connect_input.py")
    fake_nuke = ModuleType("nuke")
    monkeypatch.setitem(sys.modules, "nuke", fake_nuke)
    payload = _mutation_result()
    module.connect_input = MagicMock(return_value=payload)

    result = module.main.__wrapped__("Comp.Merge1", 1, "Sources.Read1", {})

    assert result["success"] is True
    assert result["message"] == "Connected and verified Nuke input"


def test_delete_node_adapter_passes_exact_identity_and_returns_only_verified_success(monkeypatch):
    module = _load_adapter("nuke-node-graph/scripts/delete_node.py")
    fake_nuke = ModuleType("nuke")
    monkeypatch.setitem(sys.modules, "nuke", fake_nuke)
    payload = _mutation_result()
    module.delete_node = MagicMock(return_value=payload)
    identity = {"name": "Beauty", "full_name": "Comp.Beauty", "class": "VendorNode"}
    digest = {
        "version": "nuke-scene-v1",
        "algorithm": "sha256",
        "value": "a" * 64,
        "state": "available",
        "omissions": [],
    }

    result = module.main.__wrapped__("Comp.Beauty", identity, digest, ignored="metadata")

    module.delete_node.assert_called_once_with(
        fake_nuke,
        node_path="Comp.Beauty",
        expected_node_identity=identity,
        expected_scene_digest=digest,
    )
    assert result["success"] is True
    assert result["context"] == payload
    assert "metadata" not in str(result)


@pytest.mark.parametrize(("status", "effect"), [("completed", "mismatch"), ("failed", "verified")])
def test_delete_node_adapter_never_outer_success_without_completed_verified(monkeypatch, status, effect):
    module = _load_adapter("nuke-node-graph/scripts/delete_node.py")
    fake_nuke = ModuleType("nuke")
    monkeypatch.setitem(sys.modules, "nuke", fake_nuke)
    payload = _mutation_result(status, effect, {"phase": "mutation", "code": "probe", "details": {}})
    module.delete_node = MagicMock(return_value=payload)

    result = module.main.__wrapped__("Node", {}, {})

    assert result["success"] is False
    assert result["context"] == payload


@pytest.mark.parametrize("adapter", ["create_node", "connect_input"])
@pytest.mark.parametrize(("status", "effect"), [("completed", "mismatch"), ("failed", "verified")])
def test_graph_mutation_adapters_never_outer_success_non_verified_outcomes(monkeypatch, adapter, status, effect):
    module = _load_adapter("nuke-node-graph/scripts/{}.py".format(adapter))
    fake_nuke = ModuleType("nuke")
    monkeypatch.setitem(sys.modules, "nuke", fake_nuke)
    payload = _mutation_result(status, effect, {"phase": "mutation", "code": "probe", "details": {}})
    setattr(module, adapter, MagicMock(return_value=payload))

    if adapter == "create_node":
        result = module.main.__wrapped__("NoOp", "Node", "Root", {})
    else:
        result = module.main.__wrapped__("Merge1", 0, None, {})

    assert result["success"] is False
    assert result["context"] == payload
