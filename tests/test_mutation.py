from __future__ import annotations

import copy
import json
import math

import pytest

from dcc_mcp_nuke.mutation import set_knob
from dcc_mcp_nuke.observation import ObservationError, list_nodes


class FakeKnob:
    def __init__(
        self,
        value,
        *,
        set_error=False,
        apply_before_set_error=False,
        read_error=False,
        script_error=False,
        stored_value=None,
        has_stored_value=False,
        set_error_message="private mutation failure",
    ):
        self._value = value
        self._set_error = set_error
        self._apply_before_set_error = apply_before_set_error
        self._read_error = read_error
        self._script_error = script_error
        self._stored_value = stored_value
        self._has_stored_value = has_stored_value
        self._set_error_message = set_error_message
        self.set_calls = []

    def value(self):
        if self._read_error:
            raise RuntimeError("private read failure")
        return self._value

    def setValue(self, value, *args):
        self.set_calls.append((value, *args))
        if self._set_error and not self._apply_before_set_error:
            raise RuntimeError(self._set_error_message)
        if self._has_stored_value:
            self._value = self._stored_value
        elif args:
            updated = list(self._value)
            updated[args[0]] = value
            self._value = updated
        else:
            self._value = value
        if self._set_error:
            raise RuntimeError(self._set_error_message)

    def toScript(self, _quote, _context):
        if self._script_error:
            raise RuntimeError("private persistent failure")
        return json.dumps(self._value, sort_keys=True, separators=(",", ":"))

    def Class(self):
        return "Double_Knob"

    def visible(self):
        return True

    def enabled(self):
        return True

    def isAnimated(self):
        return False

    def hasExpression(self, _index=0):
        return False

    def getLink(self):
        return None

    def arraySize(self):
        return len(self._value) if isinstance(self._value, list) else 1

    def values(self):
        raise AttributeError("not an enum")


class FakeNode:
    def __init__(self, full_name, knobs):
        self._full_name = full_name
        self._knobs = knobs

    def name(self):
        return self._full_name.rsplit(".", 1)[-1]

    def fullName(self):
        return self._full_name

    def Class(self):
        return "NoOp"

    def knobs(self):
        return self._knobs

    def inputs(self):
        return 0

    def isSelected(self):
        return False

    def xpos(self):
        return 0

    def ypos(self):
        return 0


class FakeRoot(FakeNode):
    def __init__(self):
        super().__init__("Root", {})


class FakeNuke:
    def __init__(self, nodes, *, fail_on_all_nodes_call=None):
        self._nodes = nodes
        self._root = FakeRoot()
        self._all_nodes_call_count = 0
        self._fail_on_all_nodes_call = fail_on_all_nodes_call

    def root(self):
        return self._root

    def allNodes(self, filter=None, group=None, recurseGroups=False):
        self._all_nodes_call_count += 1
        if self._all_nodes_call_count == self._fail_on_all_nodes_call:
            raise RuntimeError("private graph probe failure")
        assert filter is None
        assert group is self._root
        assert recurseGroups is True
        return list(self._nodes)


class IdentityDriftNuke(FakeNuke):
    def __init__(self, detached_node, current_node):
        super().__init__([current_node])
        self._detached_node = detached_node
        self._current_node = current_node

    def allNodes(self, filter=None, group=None, recurseGroups=False):
        self._all_nodes_call_count += 1
        assert filter is None
        assert group is self._root
        assert recurseGroups is True
        if self._all_nodes_call_count == 1:
            return [self._detached_node]
        return [self._current_node]


class ExplodingNodes:
    def __init__(self, reason):
        self._reason = reason

    def __iter__(self):
        raise RuntimeError(self._reason)


class ObservationErrorNodes:
    def __init__(self, error):
        self._error = error

    def __iter__(self):
        raise self._error


class SequencedNuke(FakeNuke):
    def __init__(self, node_sequences):
        first = node_sequences[0]
        super().__init__(first if isinstance(first, list) else [])
        self._node_sequences = list(node_sequences)

    def allNodes(self, filter=None, group=None, recurseGroups=False):
        self._all_nodes_call_count += 1
        assert filter is None
        assert group is self._root
        assert recurseGroups is True
        return self._node_sequences.pop(0)


def _expected_digest(nuke):
    digest = list_nodes(nuke)["scene_digest"]
    assert digest["state"] == "available"
    return digest


def _invoke(nuke, knob, value=2.0, **kwargs):
    expected = kwargs.pop("expected_scene_digest", None)
    if expected is None:
        expected = _expected_digest(nuke)
    return set_knob(
        nuke,
        node_path=kwargs.pop("node_path", "Group.Grade1"),
        knob_name=kwargs.pop("knob_name", "gain"),
        value=value,
        expected_scene_digest=expected,
        **kwargs,
    )


def _assert_rejected_without_mutation(result, knob, code):
    assert knob.set_calls == []
    assert result["execution_status"] == "rejected"
    assert result["effect_verification"] == "ambiguous"
    assert result["mutation_may_have_completed"] is False
    assert result["retry_safe"] is True
    assert result["error"]["code"] == code


def test_set_knob_scalar_success_has_immediate_readback_and_after_digest():
    knob = FakeKnob(1.0)
    nuke = FakeNuke([FakeNode("Group.Grade1", {"gain": knob})])
    before = _expected_digest(nuke)

    result = set_knob(
        nuke,
        node_path="Group.Grade1",
        knob_name="gain",
        value=2.0,
        expected_scene_digest=before,
    )

    assert knob.set_calls == [(2.0,)]
    assert result["execution_status"] == "completed"
    assert result["effect_verification"] == "verified"
    assert result["before_scene_digest"] == before
    assert result["after_scene_digest"] == _expected_digest(nuke)
    assert result["after_scene_digest"] != before
    assert result["readback"]["node"]["full_name"] == "Group.Grade1"
    assert result["readback"]["value"] == 2.0
    assert result["mutation_may_have_completed"] is True
    assert result["retry_safe"] is False
    assert result["error"] is None


def test_set_knob_does_not_mutate_a_handle_resolved_before_digest_identity_drift():
    detached_knob = FakeKnob(1.0)
    current_knob = FakeKnob(2.0)
    detached = FakeNode("Group.Grade1", {"gain": detached_knob})
    current = FakeNode("Group.Grade1", {"gain": current_knob})
    expected = _expected_digest(FakeNuke([current]))
    nuke = IdentityDriftNuke(detached, current)

    result = set_knob(
        nuke,
        node_path="Group.Grade1",
        knob_name="gain",
        value=2.0,
        expected_scene_digest=expected,
    )

    assert detached_knob.set_calls == []
    assert current_knob.set_calls == []
    assert result["execution_status"] == "rejected"
    assert result["effect_verification"] == "ambiguous"
    assert result["error"]["code"] == "stale_scene_digest"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"version": "nuke-scene-v2"}, "invalid_expected_scene_digest"),
        ({"algorithm": "sha512"}, "invalid_expected_scene_digest"),
        ({"value": "not-a-sha256"}, "invalid_expected_scene_digest"),
        ({"state": "partial", "omissions": [{"field": "x", "reason": "missing"}]}, "invalid_expected_scene_digest"),
    ],
)
def test_set_knob_rejects_invalid_or_partial_caller_digest_before_mutation(change, code):
    knob = FakeKnob(1.0)
    nuke = FakeNuke([FakeNode("Group.Grade1", {"gain": knob})])
    expected = _expected_digest(nuke)
    expected.update(change)

    result = _invoke(nuke, knob, expected_scene_digest=expected)

    _assert_rejected_without_mutation(result, knob, code)
    assert result["before_scene_digest"] is None


def test_set_knob_rejects_caller_digest_field_omission_before_mutation():
    knob = FakeKnob(1.0)
    nuke = FakeNuke([FakeNode("Group.Grade1", {"gain": knob})])
    expected = _expected_digest(nuke)
    expected.pop("omissions")

    result = _invoke(nuke, knob, expected_scene_digest=expected)

    _assert_rejected_without_mutation(result, knob, "invalid_expected_scene_digest")


@pytest.mark.parametrize(
    ("value", "component_index", "code"),
    [
        (object(), None, "invalid_knob_value"),
        (math.nan, None, "invalid_knob_value"),
        ({1: "non-string key"}, None, "invalid_knob_value"),
        (2.0, -1, "invalid_component_index"),
        (2.0, True, "invalid_component_index"),
    ],
)
def test_set_knob_rejects_non_json_safe_value_or_invalid_component(value, component_index, code):
    knob = FakeKnob(1.0)
    nuke = FakeNuke([FakeNode("Group.Grade1", {"gain": knob})])

    result = _invoke(nuke, knob, value=value, component_index=component_index)

    _assert_rejected_without_mutation(result, knob, code)


def test_set_knob_rejects_stale_digest_before_mutation():
    knob = FakeKnob(1.0)
    nuke = FakeNuke([FakeNode("Group.Grade1", {"gain": knob})])
    stale = copy.deepcopy(_expected_digest(nuke))
    stale["value"] = "0" * 64 if stale["value"] != "0" * 64 else "1" * 64

    result = _invoke(nuke, knob, expected_scene_digest=stale)

    _assert_rejected_without_mutation(result, knob, "stale_scene_digest")
    assert result["before_scene_digest"] == _expected_digest(nuke)


def test_set_knob_rejects_current_partial_digest_before_mutation():
    knob = FakeKnob(1.0, script_error=True)
    nuke = FakeNuke([FakeNode("Group.Grade1", {"gain": knob})])
    partial = list_nodes(nuke)["scene_digest"]
    assert partial["state"] == "partial"

    result = _invoke(nuke, knob, expected_scene_digest={**partial, "state": "available", "omissions": []})

    _assert_rejected_without_mutation(result, knob, "current_scene_digest_partial")
    assert result["before_scene_digest"] == partial


def test_set_knob_requires_exact_full_path_even_with_duplicate_local_names():
    left = FakeKnob(1.0)
    right = FakeKnob(1.0)
    nuke = FakeNuke([FakeNode("Left.Grade1", {"gain": left}), FakeNode("Right.Grade1", {"gain": right})])
    expected = _expected_digest(nuke)

    rejected = set_knob(
        nuke,
        node_path="Grade1",
        knob_name="gain",
        value=2.0,
        expected_scene_digest=expected,
    )
    completed = set_knob(
        nuke,
        node_path="Left.Grade1",
        knob_name="gain",
        value=2.0,
        expected_scene_digest=expected,
    )

    _assert_rejected_without_mutation(rejected, right, "node_not_found")
    assert left.set_calls == [(2.0,)]
    assert completed["effect_verification"] == "verified"


def test_set_knob_rejects_missing_knob_before_mutation():
    existing = FakeKnob(1.0)
    nuke = FakeNuke([FakeNode("Group.Grade1", {"gain": existing})])

    result = _invoke(nuke, existing, knob_name="missing")

    _assert_rejected_without_mutation(result, existing, "knob_not_found")


def test_set_knob_component_success_uses_one_indexed_primary_call():
    knob = FakeKnob([1.0, 1.0, 1.0])
    nuke = FakeNuke([FakeNode("Group.Grade1", {"gain": knob})])

    result = _invoke(nuke, knob, value=2.0, component_index=1)

    assert knob.set_calls == [(2.0, 1)]
    assert result["execution_status"] == "completed"
    assert result["effect_verification"] == "verified"
    assert result["readback"]["value"] == [1.0, 2.0, 1.0]


@pytest.mark.parametrize(
    ("requested", "stored", "effect"),
    [
        (True, 1, "mismatch"),
        (1, 1.0, "mismatch"),
        (-0.0, 0.0, "mismatch"),
        ({"a": 1, "b": [True]}, {"b": [True], "a": 1}, "verified"),
    ],
)
def test_set_knob_readback_comparison_is_type_sensitive(requested, stored, effect):
    knob = FakeKnob(0, stored_value=stored, has_stored_value=True)
    nuke = FakeNuke([FakeNode("Group.Grade1", {"gain": knob})])

    result = _invoke(nuke, knob, value=requested)

    assert result["execution_status"] == "completed"
    assert result["effect_verification"] == effect
    if requested == 0.0 and stored == 0.0:
        assert math.copysign(1.0, requested) != math.copysign(1.0, stored)


@pytest.mark.parametrize(
    ("knob", "effect"),
    [
        (FakeKnob(1.0, set_error=True, apply_before_set_error=True), "verified"),
        (FakeKnob(1.0, set_error=True), "mismatch"),
        (FakeKnob(1.0, set_error=True, read_error=True), "ambiguous"),
    ],
)
def test_set_knob_mutator_exception_still_probes_and_reports_truthfully(knob, effect):
    nuke = FakeNuke([FakeNode("Group.Grade1", {"gain": knob})])

    result = _invoke(nuke, knob)

    assert knob.set_calls == [(2.0,)]
    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == effect
    assert result["after_scene_digest"] is not None
    assert result["mutation_may_have_completed"] is True
    assert result["retry_safe"] is False
    assert result["error"]["phase"] == "mutation"
    assert result["error"]["code"] == "set_value_failed"


def test_set_knob_preserves_a_bounded_runtime_exception_reason():
    reason = "Nuke rejected the knob value: " + "x" * 2_000
    knob = FakeKnob(1.0, set_error=True, set_error_message=reason)
    nuke = FakeNuke([FakeNode("Group.Grade1", {"gain": knob})])

    result = _invoke(nuke, knob)

    details = result["error"]["details"]
    assert details["exception_type"] == "RuntimeError"
    assert details["message"].startswith("Nuke rejected the knob value: ")
    assert details["message"] == reason[:1_024]


def test_set_knob_preserves_digest_runtime_exception_reason():
    knob = FakeKnob(1.0)
    node = FakeNode("Group.Grade1", {"gain": knob})
    expected = _expected_digest(FakeNuke([node]))
    nuke = SequencedNuke([ExplodingNodes("digest enumeration changed")])

    result = set_knob(
        nuke,
        node_path="Group.Grade1",
        knob_name="gain",
        value=2.0,
        expected_scene_digest=expected,
    )

    assert result["execution_status"] == "rejected"
    assert result["error"]["code"] == "scene_digest_unavailable"
    assert result["error"]["details"]["message"] == "digest enumeration changed"


def test_observation_error_details_cannot_override_bounded_exception_diagnostics():
    knob = FakeKnob(1.0)
    node = FakeNode("Group.Grade1", {"gain": knob})
    expected = _expected_digest(FakeNuke([node]))
    reason = "authoritative observation reason: " + "x" * 2_048
    observation_error = ObservationError("observation_unavailable", reason, field="nodes")
    observation_error.details.update(
        {
            "message": "y" * 2_048,
            "exception_type": "CallerOverride",
            "observation_code": "caller_override",
        }
    )
    nuke = SequencedNuke([ObservationErrorNodes(observation_error)])

    result = set_knob(
        nuke,
        node_path="Group.Grade1",
        knob_name="gain",
        value=2.0,
        expected_scene_digest=expected,
    )

    details = result["error"]["details"]
    assert details["field"] == "nodes"
    assert details["observation_code"] == "observation_unavailable"
    assert details["exception_type"] == "ObservationError"
    assert details["message"] == reason[:1_024]


def test_set_knob_preserves_resolution_runtime_exception_reason():
    knob = FakeKnob(1.0)
    node = FakeNode("Group.Grade1", {"gain": knob})
    expected = _expected_digest(FakeNuke([node]))
    nuke = SequencedNuke([[node], ExplodingNodes("exact node resolution changed")])

    result = set_knob(
        nuke,
        node_path="Group.Grade1",
        knob_name="gain",
        value=2.0,
        expected_scene_digest=expected,
    )

    assert result["execution_status"] == "rejected"
    assert result["error"]["code"] == "knob_resolution_failed"
    assert result["error"]["details"]["message"] == "exact node resolution changed"


def test_set_knob_preserves_readback_runtime_exception_reason():
    knob = FakeKnob(1.0)
    node = FakeNode("Group.Grade1", {"gain": knob})
    expected = _expected_digest(FakeNuke([node]))
    nuke = SequencedNuke([[node], [node], ExplodingNodes("readback enumeration changed"), [node]])

    result = set_knob(
        nuke,
        node_path="Group.Grade1",
        knob_name="gain",
        value=2.0,
        expected_scene_digest=expected,
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "ambiguous"
    assert result["error"]["code"] == "readback_unavailable"
    diagnostic = result["error"]["details"]["errors"][0]
    assert diagnostic["probe"] == "readback"
    assert diagnostic["message"] == "readback enumeration changed"


def test_set_knob_readback_failure_is_not_outer_success_candidate():
    knob = FakeKnob(1.0, read_error=True)
    nuke = FakeNuke([FakeNode("Group.Grade1", {"gain": knob})])

    result = _invoke(nuke, knob)

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "ambiguous"
    assert result["readback"]["value_state"] == "unavailable"
    assert result["after_scene_digest"] is not None
    assert result["error"]["phase"] == "verification"
    assert result["error"]["code"] == "readback_unavailable"


def test_set_knob_after_digest_failure_is_ambiguous_and_not_success():
    knob = FakeKnob(1.0)
    nuke = FakeNuke([FakeNode("Group.Grade1", {"gain": knob})], fail_on_all_nodes_call=5)

    result = _invoke(nuke, knob)

    assert knob.set_calls == [(2.0,)]
    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "ambiguous"
    assert result["readback"]["value"] == 2.0
    assert result["after_scene_digest"] is None
    assert result["error"]["phase"] == "verification"
    assert result["error"]["code"] == "after_scene_digest_unavailable"
