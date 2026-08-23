from __future__ import annotations

import copy
import json

import pytest

from dcc_mcp_nuke.mutation import connect_input, create_node, delete_node
from dcc_mcp_nuke.observation import list_nodes


class FakeKnob:
    def __init__(self, value):
        self._value = value

    def value(self):
        return self._value

    def toScript(self, _quote, _context):
        return json.dumps(self._value, sort_keys=True, separators=(",", ":"))


class FakeNode:
    def __init__(self, full_name, node_class="NoOp", *, inputs=(), group=False, maximum_inputs=1_024):
        self._full_name = full_name
        self._class = node_class
        self._inputs = list(inputs)
        self._group = group
        self._maximum_inputs = maximum_inputs
        self._nuke = None
        self.set_input_calls = []
        self.set_name_calls = []
        self.set_input_error = None
        self.apply_before_set_input_error = False
        self.set_input_result = True
        self.can_set_input_result = True
        self.input_error = None
        self.input_error_on_call = None
        self.input_calls = 0
        self.run_error_before_callback = None
        self.run_error_after_callback = None

    def name(self):
        return self._full_name.rsplit(".", 1)[-1]

    def fullName(self):
        return self._full_name

    def Class(self):
        return self._class

    def knobs(self):
        return {}

    def inputs(self):
        return len(self._inputs)

    def input(self, index):
        self.input_calls += 1
        if self.input_error == index and (
            self.input_error_on_call is None or self.input_calls == self.input_error_on_call
        ):
            raise RuntimeError("private input readback failure")
        return self._inputs[index] if index < len(self._inputs) else None

    def setInput(self, index, source):
        self.set_input_calls.append((index, source))
        if self.set_input_error and not self.apply_before_set_input_error:
            raise RuntimeError(self.set_input_error)
        if self.set_input_result is False and not self.apply_before_set_input_error:
            return False
        while len(self._inputs) <= index:
            self._inputs.append(None)
        self._inputs[index] = source
        if self.set_input_error:
            raise RuntimeError(self.set_input_error)
        return self.set_input_result

    def maximumInputs(self):
        return self._maximum_inputs

    def maxInputs(self):
        return self._maximum_inputs

    def canSetInput(self, _index, _source):
        return self.can_set_input_result

    def setName(self, name):
        self.set_name_calls.append(name)
        parent = self._full_name.rsplit(".", 1)[0] if "." in self._full_name else ""
        self._full_name = "{}.{}".format(parent, name) if parent else name

    def run(self, callable_):
        if not self._group:
            raise RuntimeError("not a group")
        previous = self._nuke._current_parent
        self._nuke._current_parent = self
        try:
            if self.run_error_before_callback:
                raise RuntimeError(self.run_error_before_callback)
            result = callable_()
            if self.run_error_after_callback:
                raise RuntimeError(self.run_error_after_callback)
            return result
        finally:
            self._nuke._current_parent = previous

    def isSelected(self):
        return False

    def xpos(self):
        return 0

    def ypos(self):
        return 0


class FakeRoot(FakeNode):
    def __init__(self):
        super().__init__("Root", "Root", group=True)


class EqualHandleNode(FakeNode):
    def __init__(self, *args, handle_identity, **kwargs):
        super().__init__(*args, **kwargs)
        self._handle_identity = handle_identity

    def __eq__(self, other):
        return isinstance(other, EqualHandleNode) and self._handle_identity == other._handle_identity


class InvalidEqualityNode(FakeNode):
    def __init__(self, *args, equality_result=None, equality_error=False, **kwargs):
        super().__init__(*args, **kwargs)
        self._equality_result = equality_result
        self._equality_error = equality_error

    def __eq__(self, _other):
        if self._equality_error:
            raise RuntimeError("wrapper equality unavailable")
        return self._equality_result


class MaxInputsOnlyNode(FakeNode):
    maximumInputs = None


class FakeNuke:
    def __init__(self, nodes=()):
        self._nodes = list(nodes)
        self._root = FakeRoot()
        self._current_parent = None
        self.create_calls = []
        self.create_error = None
        self.apply_before_create_error = False
        self.created_class = None
        self.created_name = None
        self.delete_calls = []
        self.delete_error = None
        self.apply_before_delete_error = False
        self.delete_replacement = None
        for node in [self._root, *self._nodes]:
            node._nuke = self

    def root(self):
        return self._root

    def allNodes(self, filter=None, group=None, recurseGroups=False):
        assert filter is None
        assert group is self._root
        assert recurseGroups is True
        return list(self._nodes)

    def createNode(self, node_class, inpanel=False):
        self.create_calls.append((node_class, inpanel, self._current_parent))
        if self.create_error and not self.apply_before_create_error:
            raise RuntimeError(self.create_error)
        parent_path = "" if self._current_parent is self._root else self._current_parent.fullName()
        local_name = self.created_name or "{}1".format(node_class)
        full_name = "{}.{}".format(parent_path, local_name) if parent_path else local_name
        node = FakeNode(full_name, self.created_class or node_class)
        node._nuke = self
        self._nodes.append(node)
        if self.create_error:
            raise RuntimeError(self.create_error)
        return node

    def delete(self, node):
        self.delete_calls.append(node)
        if self.delete_error and not self.apply_before_delete_error:
            raise RuntimeError(self.delete_error)
        self._nodes = [candidate for candidate in self._nodes if candidate is not node]
        if self.delete_replacement is not None:
            self.delete_replacement._nuke = self
            self._nodes.append(self.delete_replacement)
        if self.delete_error:
            raise RuntimeError(self.delete_error)


class SequencedNuke(FakeNuke):
    def __init__(self, nodes, sequences):
        super().__init__(nodes)
        self._sequences = list(sequences)

    def allNodes(self, filter=None, group=None, recurseGroups=False):
        assert filter is None
        assert group is self._root
        assert recurseGroups is True
        if self._sequences:
            sequence = self._sequences.pop(0)
            return list(self._nodes if sequence is None else sequence)
        return list(self._nodes)


class ReadbackFailureNuke(FakeNuke):
    def __init__(self, nodes=(), *, fail_on_call):
        super().__init__(nodes)
        self._all_nodes_calls = 0
        self._fail_on_call = fail_on_call

    def allNodes(self, filter=None, group=None, recurseGroups=False):
        self._all_nodes_calls += 1
        if self._all_nodes_calls == self._fail_on_call:
            raise RuntimeError("current graph readback failed")
        return super().allNodes(filter=filter, group=group, recurseGroups=recurseGroups)


class ThrowingDeleteLookupNuke(FakeNuke):
    @property
    def delete(self):
        raise RuntimeError("private delete lookup failure:" + "x" * 2_000)


class PropertyDeleteNuke(FakeNuke):
    def __init__(self, nodes=(), *, apply_before_error):
        super().__init__(nodes)
        self.apply_before_error = apply_before_error
        self.delete_lookup_calls = 0

    @property
    def delete(self):
        self.delete_lookup_calls += 1

        def invoke(node):
            self.delete_calls.append(node)
            if self.apply_before_error:
                self._nodes.remove(node)
            raise RuntimeError("callable delete failure")

        return invoke


def _expected_digest(nuke):
    digest = list_nodes(nuke)["scene_digest"]
    assert digest["state"] == "available"
    return digest


def _identity(node):
    return {"name": node.name(), "full_name": node.fullName(), "class": node.Class()}


def test_delete_node_removes_one_exact_arbitrary_node_and_verifies_absence():
    target = FakeNode("Comp.VendorBeauty", "VendorCustomNode")
    nuke = FakeNuke([target])

    result = delete_node(
        nuke,
        node_path="Comp.VendorBeauty",
        expected_node_identity=_identity(target),
        expected_scene_digest=_expected_digest(nuke),
    )

    assert nuke.delete_calls == [target]
    assert result["execution_status"] == "completed"
    assert result["effect_verification"] == "verified"
    assert result["readback"] == {"node_path": "Comp.VendorBeauty", "state": "absent"}
    assert result["mutation_may_have_completed"] is True
    assert result["retry_safe"] is False
    assert result["error"] is None


@pytest.mark.parametrize(
    ("node_path", "expected_identity", "code"),
    [
        ("", {"name": "Node", "full_name": "Node", "class": "NoOp"}, "invalid_node_path"),
        ("Root", {"name": "Root", "full_name": "Root", "class": "Root"}, "root_delete_forbidden"),
        ("Node", {"name": "Node", "full_name": "Node"}, "invalid_expected_node_identity"),
        (
            "Node",
            {"name": "Node", "full_name": "Node", "class": "NoOp", "extra": "value"},
            "invalid_expected_node_identity",
        ),
        ("Node", {"name": "", "full_name": "Node", "class": "NoOp"}, "invalid_expected_node_identity"),
        (
            "Node",
            {"name": "Node", "full_name": "Elsewhere.Node", "class": "NoOp"},
            "expected_node_path_mismatch",
        ),
    ],
)
def test_delete_node_rejects_invalid_or_root_identity_before_observation(node_path, expected_identity, code):
    target = FakeNode("Node")
    nuke = FakeNuke([target])

    result = delete_node(
        nuke,
        node_path=node_path,
        expected_node_identity=expected_identity,
        expected_scene_digest=_expected_digest(nuke),
    )

    assert nuke.delete_calls == []
    assert result["execution_status"] == "rejected"
    assert result["before_scene_digest"] is None
    assert result["error"]["code"] == code


def test_delete_node_rejects_stale_digest_before_exact_node_resolution():
    detached = FakeNode("Comp.Target", "NoOp")
    current = FakeNode("Comp.Target", "NoOp")
    expected = _expected_digest(FakeNuke([current]))
    stale = copy.deepcopy(expected)
    stale["value"] = "0" * 64 if expected["value"] != "0" * 64 else "1" * 64
    nuke = SequencedNuke([current], [[detached], None])

    result = delete_node(
        nuke,
        node_path="Comp.Target",
        expected_node_identity=_identity(current),
        expected_scene_digest=stale,
    )

    assert nuke.delete_calls == []
    assert result["execution_status"] == "rejected"
    assert result["error"]["code"] == "stale_scene_digest"


@pytest.mark.parametrize("field", ["name", "class"])
def test_delete_node_exact_expected_identity_is_a_material_delete_gate(field):
    target = FakeNode("Comp.Target", "VendorNode")
    nuke = FakeNuke([target])
    expected_identity = _identity(target)
    expected_identity[field] = "different"

    result = delete_node(
        nuke,
        node_path="Comp.Target",
        expected_node_identity=expected_identity,
        expected_scene_digest=_expected_digest(nuke),
    )

    assert nuke.delete_calls == []
    assert result["execution_status"] == "rejected"
    assert result["error"]["code"] == "stale_node_identity"
    assert result["readback"] == {**_identity(target), "state": "present"}


@pytest.mark.parametrize(
    ("apply_before_error", "effect", "readback_state"),
    [(True, "verified", "absent"), (False, "mismatch", "present")],
)
def test_delete_node_exception_still_probes_exact_absence(apply_before_error, effect, readback_state):
    target = FakeNode("Comp.Target", "NoOp")
    nuke = FakeNuke([target])
    nuke.delete_error = "private delete failure"
    nuke.apply_before_delete_error = apply_before_error

    result = delete_node(
        nuke,
        node_path="Comp.Target",
        expected_node_identity=_identity(target),
        expected_scene_digest=_expected_digest(nuke),
    )

    assert nuke.delete_calls == [target]
    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == effect
    assert result["readback"]["state"] == readback_state
    assert result["mutation_may_have_completed"] is True
    assert result["retry_safe"] is False
    assert result["error"]["code"] == "delete_node_failed"


def test_delete_node_rejects_throwing_entrypoint_lookup_before_mutation_start():
    target = FakeNode("Comp.Target", "NoOp")
    nuke = ThrowingDeleteLookupNuke([target])

    result = delete_node(
        nuke,
        node_path="Comp.Target",
        expected_node_identity=_identity(target),
        expected_scene_digest=_expected_digest(nuke),
    )

    assert nuke.delete_calls == []
    assert result["execution_status"] == "rejected"
    assert result["effect_verification"] == "ambiguous"
    assert result["mutation_may_have_completed"] is False
    assert result["retry_safe"] is True
    assert result["error"]["phase"] == "precondition"
    assert result["error"]["code"] == "delete_capability_unavailable"
    assert result["error"]["details"]["exception_type"] == "RuntimeError"
    assert len(result["error"]["details"]["message"]) == 1_024


def test_delete_node_rejects_non_callable_entrypoint_before_mutation_start():
    target = FakeNode("Comp.Target", "NoOp")
    nuke = FakeNuke([target])
    nuke.delete = 42

    result = delete_node(
        nuke,
        node_path="Comp.Target",
        expected_node_identity=_identity(target),
        expected_scene_digest=_expected_digest(nuke),
    )

    assert nuke.delete_calls == []
    assert result["execution_status"] == "rejected"
    assert result["effect_verification"] == "ambiguous"
    assert result["mutation_may_have_completed"] is False
    assert result["retry_safe"] is True
    assert result["error"]["phase"] == "precondition"
    assert result["error"]["code"] == "delete_capability_unavailable"
    assert result["error"]["details"] == {"field": "delete", "observed_type": "int"}


@pytest.mark.parametrize(
    ("apply_before_error", "effect", "readback_state"),
    [(True, "verified", "absent"), (False, "mismatch", "present")],
)
def test_delete_node_resolved_callable_exception_keeps_effect_truth(apply_before_error, effect, readback_state):
    target = FakeNode("Comp.Target", "NoOp")
    nuke = PropertyDeleteNuke([target], apply_before_error=apply_before_error)

    result = delete_node(
        nuke,
        node_path="Comp.Target",
        expected_node_identity=_identity(target),
        expected_scene_digest=_expected_digest(nuke),
    )

    assert nuke.delete_lookup_calls == 1
    assert nuke.delete_calls == [target]
    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == effect
    assert result["readback"]["state"] == readback_state
    assert result["mutation_may_have_completed"] is True
    assert result["retry_safe"] is False
    assert result["error"]["code"] == "delete_node_failed"


def test_delete_node_same_path_replacement_is_not_verified_absence():
    target = FakeNode("Comp.Target", "NoOp")
    replacement = FakeNode("Comp.Target", "NoOp")
    nuke = FakeNuke([target])
    nuke.delete_replacement = replacement

    result = delete_node(
        nuke,
        node_path="Comp.Target",
        expected_node_identity=_identity(target),
        expected_scene_digest=_expected_digest(nuke),
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "mismatch"
    assert result["readback"] == {**_identity(replacement), "state": "present"}
    assert result["error"]["code"] == "handle_identity_drift"


def test_delete_node_normal_return_with_remaining_node_is_a_visible_mismatch():
    target = FakeNode("Comp.Target", "NoOp")
    nuke = FakeNuke([target])

    def no_effect_delete(node):
        nuke.delete_calls.append(node)

    nuke.delete = no_effect_delete
    result = delete_node(
        nuke,
        node_path="Comp.Target",
        expected_node_identity=_identity(target),
        expected_scene_digest=_expected_digest(nuke),
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "mismatch"
    assert result["readback"] == {**_identity(target), "state": "present"}
    assert result["error"]["code"] == "node_still_present"


def test_delete_node_ignores_mutator_return_value_and_uses_absence_readback():
    target = FakeNode("Comp.Target", "NoOp")
    nuke = FakeNuke([target])

    def false_return_after_effect(node):
        nuke.delete_calls.append(node)
        nuke._nodes.remove(node)
        return False

    nuke.delete = false_return_after_effect
    result = delete_node(
        nuke,
        node_path="Comp.Target",
        expected_node_identity=_identity(target),
        expected_scene_digest=_expected_digest(nuke),
    )

    assert result["execution_status"] == "completed"
    assert result["effect_verification"] == "verified"
    assert result["readback"]["state"] == "absent"
    assert result["error"] is None


def test_delete_node_readback_failure_is_ambiguous_and_not_success():
    target = FakeNode("Comp.Target", "NoOp")
    nuke = ReadbackFailureNuke([target], fail_on_call=4)

    result = delete_node(
        nuke,
        node_path="Comp.Target",
        expected_node_identity=_identity(target),
        expected_scene_digest=_expected_digest(nuke),
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "ambiguous"
    assert result["readback"] is None
    assert result["after_scene_digest"] is not None
    assert result["error"]["code"] == "readback_unavailable"


def test_delete_node_absence_with_unavailable_after_digest_is_ambiguous():
    target = FakeNode("Comp.Target", "NoOp")
    nuke = ReadbackFailureNuke([target], fail_on_call=5)

    result = delete_node(
        nuke,
        node_path="Comp.Target",
        expected_node_identity=_identity(target),
        expected_scene_digest=_expected_digest(nuke),
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "ambiguous"
    assert result["readback"]["state"] == "absent"
    assert result["after_scene_digest"] is None
    assert result["error"]["code"] == "after_scene_digest_unavailable"


def test_delete_node_bounds_private_mutation_exception_details():
    target = FakeNode("Comp.Target", "NoOp")
    nuke = FakeNuke([target])
    nuke.delete_error = "private:" + "x" * 2_000

    result = delete_node(
        nuke,
        node_path="Comp.Target",
        expected_node_identity=_identity(target),
        expected_scene_digest=_expected_digest(nuke),
    )

    details = result["error"]["details"]
    assert details["exception_type"] == "RuntimeError"
    assert len(details["message"]) == 1_024
    assert "<" not in details["message"]


def test_create_node_accepts_arbitrary_class_and_reads_back_exact_created_identity():
    group = FakeNode("Comp", "Group", group=True)
    nuke = FakeNuke([group])
    before = _expected_digest(nuke)

    result = create_node(
        nuke,
        node_class="VendorCustomNode",
        node_name="BeautyPass",
        parent_path="Comp",
        expected_scene_digest=before,
    )

    assert nuke.create_calls == [("VendorCustomNode", False, group)]
    assert result["execution_status"] == "completed"
    assert result["effect_verification"] == "verified"
    assert result["readback"] == {
        "name": "BeautyPass",
        "full_name": "Comp.BeautyPass",
        "class": "VendorCustomNode",
    }
    assert result["after_scene_digest"] != before
    assert result["error"] is None
    assert nuke._current_parent is None


def test_create_node_rejects_existing_exact_desired_path_without_mutation():
    group = FakeNode("Comp", "Group", group=True)
    existing = FakeNode("Comp.BeautyPass", "NoOp")
    nuke = FakeNuke([group, existing])

    result = create_node(
        nuke,
        node_class="Grade",
        node_name="BeautyPass",
        parent_path="Comp",
        expected_scene_digest=_expected_digest(nuke),
    )

    assert nuke.create_calls == []
    assert result["execution_status"] == "rejected"
    assert result["error"]["code"] == "node_already_exists"


def test_create_node_rejects_local_parent_name_instead_of_current_group_dependency():
    left = FakeNode("Left.Comp", "Group", group=True)
    right = FakeNode("Right.Comp", "Group", group=True)
    nuke = FakeNuke([left, right])

    result = create_node(
        nuke,
        node_class="NoOp",
        node_name="Created",
        parent_path="Comp",
        expected_scene_digest=_expected_digest(nuke),
    )

    assert nuke.create_calls == []
    assert result["error"]["code"] == "node_not_found"


@pytest.mark.parametrize(
    ("node_class", "node_name", "parent_path", "code"),
    [
        ("", "Node", "Root", "invalid_node_class"),
        ("NoOp", "", "Root", "invalid_node_name"),
        ("NoOp", "Nested.Node", "Root", "invalid_node_name"),
        ("NoOp", "Node", "", "invalid_parent_path"),
    ],
)
def test_create_node_validates_typed_identity_before_observation(node_class, node_name, parent_path, code):
    nuke = FakeNuke()

    result = create_node(
        nuke,
        node_class=node_class,
        node_name=node_name,
        parent_path=parent_path,
        expected_scene_digest=_expected_digest(nuke),
    )

    assert nuke.create_calls == []
    assert result["error"]["code"] == code
    assert result["before_scene_digest"] is None


def test_create_node_mutator_exception_after_effect_still_verifies_created_node():
    nuke = FakeNuke()
    nuke.create_error = "create callback failed after insertion"
    nuke.apply_before_create_error = True
    nuke.created_name = "BeautyPass"

    result = create_node(
        nuke,
        node_class="Grade",
        node_name="BeautyPass",
        parent_path="Root",
        expected_scene_digest=_expected_digest(nuke),
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "ambiguous"
    assert result["readback"]["full_name"] == "BeautyPass"
    assert result["mutation_may_have_completed"] is True
    assert result["retry_safe"] is False
    assert result["error"]["code"] == "create_node_failed"
    assert nuke._current_parent is None


def test_create_node_resolves_current_parent_only_after_digest_check():
    detached = FakeNode("Comp", "Group", group=True)
    current = FakeNode("Comp", "Group", group=True)
    expected = _expected_digest(FakeNuke([current]))
    nuke = SequencedNuke([current], [[detached], None, None, None])
    detached._nuke = nuke

    result = create_node(
        nuke,
        node_class="NoOp",
        node_name="Created",
        parent_path="Comp",
        expected_scene_digest=expected,
    )

    assert nuke.create_calls == [("NoOp", False, current)]
    assert result["effect_verification"] == "verified"


def test_create_node_readback_failure_is_ambiguous_and_not_success():
    nuke = ReadbackFailureNuke(fail_on_call=4)
    expected = _expected_digest(nuke)

    result = create_node(
        nuke,
        node_class="NoOp",
        node_name="Created",
        parent_path="Root",
        expected_scene_digest=expected,
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "ambiguous"
    assert result["readback"] is None
    assert result["after_scene_digest"] is not None
    assert result["error"]["code"] == "readback_unavailable"


def test_create_node_returned_handle_must_correlate_with_current_exact_node():
    returned = FakeNode("Created", "NoOp")
    current = FakeNode("Created", "NoOp")
    expected = _expected_digest(FakeNuke())
    nuke = SequencedNuke([], [[], [], [current], [current]])

    def detached_create(_node_class, inpanel=False):
        assert inpanel is False
        returned._nuke = nuke
        nuke.create_calls.append(("NoOp", False, nuke._current_parent))
        return returned

    nuke.createNode = detached_create

    result = create_node(
        nuke,
        node_class="NoOp",
        node_name="Created",
        parent_path="Root",
        expected_scene_digest=expected,
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "ambiguous"
    assert result["readback"] == {"name": "Created", "full_name": "Created", "class": "NoOp"}
    assert result["error"]["code"] == "handle_identity_drift"


def test_create_node_accepts_distinct_wrappers_with_authoritative_handle_equality():
    returned = EqualHandleNode("Created", "NoOp", handle_identity="same-host-node")
    current = EqualHandleNode("Created", "NoOp", handle_identity="same-host-node")
    expected = _expected_digest(FakeNuke())
    nuke = SequencedNuke([], [[], [], [current], [current]])

    def equal_wrapper_create(_node_class, inpanel=False):
        assert inpanel is False
        returned._nuke = nuke
        return returned

    nuke.createNode = equal_wrapper_create

    result = create_node(
        nuke,
        node_class="NoOp",
        node_name="Created",
        parent_path="Root",
        expected_scene_digest=expected,
    )

    assert returned is not current
    assert result["execution_status"] == "completed"
    assert result["effect_verification"] == "verified"


@pytest.mark.parametrize("mutation_raises", [False, True])
def test_create_node_group_run_restores_preexisting_context_on_success_and_exception(mutation_raises):
    group = FakeNode("Comp", "Group", group=True)
    nuke = FakeNuke([group])
    previous_context = object()
    nuke._current_parent = previous_context
    if mutation_raises:
        nuke.create_error = "creation failed"

    result = create_node(
        nuke,
        node_class="NoOp",
        node_name="Created",
        parent_path="Comp",
        expected_scene_digest=_expected_digest(nuke),
    )

    assert nuke._current_parent is previous_context
    assert result["execution_status"] == ("failed" if mutation_raises else "completed")


@pytest.mark.parametrize(
    ("failure_phase", "expected_may_have_completed", "expected_retry_safe", "expected_create_calls"),
    [
        ("before_callback", False, True, 0),
        ("after_callback", True, False, 1),
    ],
)
def test_create_node_group_run_failure_truth_depends_on_callback_start(
    failure_phase, expected_may_have_completed, expected_retry_safe, expected_create_calls
):
    group = FakeNode("Comp", "Group", group=True)
    nuke = FakeNuke([group])
    previous_context = object()
    nuke._current_parent = previous_context
    if failure_phase == "before_callback":
        group.run_error_before_callback = "Group.run failed before callback"
    else:
        group.run_error_after_callback = "Group.run failed after callback"

    result = create_node(
        nuke,
        node_class="NoOp",
        node_name="Created",
        parent_path="Comp",
        expected_scene_digest=_expected_digest(nuke),
    )

    assert len(nuke.create_calls) == expected_create_calls
    assert nuke._current_parent is previous_context
    assert result["execution_status"] == "failed"
    assert result["mutation_may_have_completed"] is expected_may_have_completed
    assert result["retry_safe"] is expected_retry_safe


@pytest.mark.parametrize(
    "returned",
    [
        InvalidEqualityNode("Created", "NoOp", equality_error=True),
        InvalidEqualityNode("Created", "NoOp", equality_result=1),
    ],
)
def test_create_node_wrapper_equality_exception_or_non_bool_fails_closed(returned):
    current = FakeNode("Created", "NoOp")
    expected = _expected_digest(FakeNuke())
    nuke = SequencedNuke([], [[], [], [current], [current]])

    def invalid_equality_create(_node_class, inpanel=False):
        assert inpanel is False
        returned._nuke = nuke
        return returned

    nuke.createNode = invalid_equality_create

    result = create_node(
        nuke,
        node_class="NoOp",
        node_name="Created",
        parent_path="Root",
        expected_scene_digest=expected,
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "ambiguous"
    assert result["error"]["code"] == "handle_identity_drift"


def test_create_node_wrong_class_remains_mismatch_when_after_digest_fails():
    nuke = ReadbackFailureNuke(fail_on_call=5)
    expected = _expected_digest(nuke)
    nuke.created_class = "NoOp"

    result = create_node(
        nuke,
        node_class="VendorCustomNode",
        node_name="Created",
        parent_path="Root",
        expected_scene_digest=expected,
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "mismatch"
    assert result["readback"]["class"] == "NoOp"
    assert result["error"]["code"] == "after_scene_digest_unavailable"


def test_create_node_reports_mismatch_when_host_changes_requested_class():
    nuke = FakeNuke()
    nuke.created_class = "NoOp"

    result = create_node(
        nuke,
        node_class="VendorCustomNode",
        node_name="Created",
        parent_path="Root",
        expected_scene_digest=_expected_digest(nuke),
    )

    assert result["execution_status"] == "completed"
    assert result["effect_verification"] == "mismatch"
    assert result["readback"]["class"] == "NoOp"


def test_connect_input_and_disconnect_use_exact_paths_and_read_back_actual_slot():
    source = FakeNode("Sources.Read1", "Read")
    destination = FakeNode("Comp.Merge1", "Merge2", inputs=(None,))
    nuke = FakeNuke([source, destination])

    connected = connect_input(
        nuke,
        destination_path="Comp.Merge1",
        input_index=0,
        source_path="Sources.Read1",
        expected_scene_digest=_expected_digest(nuke),
    )

    assert destination.set_input_calls == [(0, source)]
    assert connected["execution_status"] == "completed"
    assert connected["effect_verification"] == "verified"
    assert connected["readback"]["destination"]["full_name"] == "Comp.Merge1"
    assert connected["readback"]["source"]["full_name"] == "Sources.Read1"

    disconnected = connect_input(
        nuke,
        destination_path="Comp.Merge1",
        input_index=0,
        source_path=None,
        expected_scene_digest=connected["after_scene_digest"],
    )

    assert destination.set_input_calls[-1] == (0, None)
    assert disconnected["effect_verification"] == "verified"
    assert disconnected["readback"]["source"] is None


@pytest.mark.parametrize("input_index", [-1, True])
def test_connect_input_rejects_invalid_slot_type_or_negative_index(input_index):
    destination = FakeNode("Comp.Merge1", "Merge2")
    nuke = FakeNuke([destination])

    result = connect_input(
        nuke,
        destination_path="Comp.Merge1",
        input_index=input_index,
        source_path=None,
        expected_scene_digest=_expected_digest(nuke),
    )

    assert destination.set_input_calls == []
    assert result["error"]["code"] == "invalid_input_index"


def test_connect_input_does_not_impose_a_fixed_512_slot_cap():
    destination = FakeNode("Merge1", "Merge2", maximum_inputs=1_000)
    nuke = FakeNuke([destination])

    result = connect_input(
        nuke,
        destination_path="Merge1",
        input_index=700,
        source_path=None,
        expected_scene_digest=_expected_digest(nuke),
    )

    assert destination.set_input_calls == [(700, None)]
    assert result["effect_verification"] == "verified"


def test_connect_input_uses_official_max_inputs_alias_when_maximum_inputs_is_unavailable():
    destination = MaxInputsOnlyNode("Merge1", "Merge2", maximum_inputs=2)
    nuke = FakeNuke([destination])

    result = connect_input(
        nuke,
        destination_path="Merge1",
        input_index=1,
        source_path=None,
        expected_scene_digest=_expected_digest(nuke),
    )

    assert destination.set_input_calls == [(1, None)]
    assert result["execution_status"] == "completed"
    assert result["effect_verification"] == "verified"


def test_connect_input_rejects_out_of_capability_slot_even_if_disconnect_is_already_none():
    destination = FakeNode("Merge1", "Merge2", maximum_inputs=1)
    nuke = FakeNuke([destination])

    result = connect_input(
        nuke,
        destination_path="Merge1",
        input_index=9,
        source_path=None,
        expected_scene_digest=_expected_digest(nuke),
    )

    assert destination.set_input_calls == []
    assert result["execution_status"] == "rejected"
    assert result["effect_verification"] == "ambiguous"
    assert result["error"]["code"] == "input_index_out_of_range"


def test_connect_input_rejects_when_destination_cannot_accept_source():
    source = FakeNode("Read1", "Read")
    destination = FakeNode("Merge1", "Merge2")
    destination.can_set_input_result = False
    nuke = FakeNuke([source, destination])

    result = connect_input(
        nuke,
        destination_path="Merge1",
        input_index=0,
        source_path="Read1",
        expected_scene_digest=_expected_digest(nuke),
    )

    assert destination.set_input_calls == []
    assert result["execution_status"] == "rejected"
    assert result["error"]["code"] == "input_connection_not_allowed"


def test_connect_input_false_return_is_mutation_failure_not_verified_completion():
    destination = FakeNode("Merge1", "Merge2", inputs=(None,))
    destination.set_input_result = False
    nuke = FakeNuke([destination])

    result = connect_input(
        nuke,
        destination_path="Merge1",
        input_index=0,
        source_path=None,
        expected_scene_digest=_expected_digest(nuke),
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "verified"
    assert result["error"]["code"] == "set_input_returned_false"


def test_connect_input_requires_exact_source_path_with_duplicate_local_names():
    left = FakeNode("Left.Read1", "Read")
    right = FakeNode("Right.Read1", "Read")
    destination = FakeNode("Merge1", "Merge2")
    nuke = FakeNuke([left, right, destination])

    result = connect_input(
        nuke,
        destination_path="Merge1",
        input_index=0,
        source_path="Read1",
        expected_scene_digest=_expected_digest(nuke),
    )

    assert destination.set_input_calls == []
    assert result["error"]["code"] == "node_not_found"


def test_connect_input_mutates_handle_resolved_after_digest_not_detached_identity():
    source = FakeNode("Read1", "Read")
    detached = FakeNode("Merge1", "Merge2", inputs=(None,))
    current = FakeNode("Merge1", "Merge2", inputs=(None,))
    expected = _expected_digest(FakeNuke([source, current]))
    nuke = SequencedNuke([source, current], [[source, detached], None, None, None])

    result = connect_input(
        nuke,
        destination_path="Merge1",
        input_index=0,
        source_path="Read1",
        expected_scene_digest=expected,
    )

    assert detached.set_input_calls == []
    assert current.set_input_calls == [(0, source)]
    assert result["effect_verification"] == "verified"


def test_connect_input_same_paths_on_detached_handles_are_not_verified():
    source_before = FakeNode("Read1", "Read")
    destination_before = FakeNode("Merge1", "Merge2", inputs=(None,))
    source_current = FakeNode("Read1", "Read")
    destination_current = FakeNode("Merge1", "Merge2", inputs=(source_current,))
    expected = _expected_digest(FakeNuke([source_before, destination_before]))
    nuke = SequencedNuke(
        [source_current, destination_current],
        [
            [source_before, destination_before],
            [source_before, destination_before],
            [source_current, destination_current],
            [source_current, destination_current],
        ],
    )

    result = connect_input(
        nuke,
        destination_path="Merge1",
        input_index=0,
        source_path="Read1",
        expected_scene_digest=expected,
    )

    assert destination_before.set_input_calls == [(0, source_before)]
    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "ambiguous"
    assert result["error"]["code"] == "handle_identity_drift"


@pytest.mark.parametrize(
    ("apply_before_error", "effect"),
    [(False, "mismatch"), (True, "verified")],
)
def test_connect_input_mutator_exception_still_probes_actual_slot(apply_before_error, effect):
    source = FakeNode("Read1", "Read")
    destination = FakeNode("Merge1", "Merge2", inputs=(None,))
    destination.set_input_error = "setInput callback failed"
    destination.apply_before_set_input_error = apply_before_error
    nuke = FakeNuke([source, destination])

    result = connect_input(
        nuke,
        destination_path="Merge1",
        input_index=0,
        source_path="Read1",
        expected_scene_digest=_expected_digest(nuke),
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == effect
    assert result["after_scene_digest"] is not None
    assert result["mutation_may_have_completed"] is True
    assert result["error"]["code"] == "set_input_failed"


def test_connect_input_readback_failure_is_ambiguous_and_not_success():
    source = FakeNode("Read1", "Read")
    destination = FakeNode("Merge1", "Merge2", inputs=(None,))
    nuke = FakeNuke([source, destination])
    expected = _expected_digest(nuke)
    destination.input_error = 0
    destination.input_error_on_call = 3

    result = connect_input(
        nuke,
        destination_path="Merge1",
        input_index=0,
        source_path="Read1",
        expected_scene_digest=expected,
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "ambiguous"
    assert result["readback"] is None
    assert result["error"]["code"] == "readback_unavailable"
    diagnostic = result["error"]["details"]["errors"][0]
    assert diagnostic["cause"]["exception_type"] == "RuntimeError"
    assert diagnostic["cause"]["message"] == "private input readback failure"


def test_connect_input_wrong_source_remains_mismatch_when_after_digest_fails():
    requested = FakeNode("Read1", "Read")
    actual = FakeNode("Read2", "Read")
    destination = FakeNode("Merge1", "Merge2", inputs=(actual,))
    destination.set_input_result = False
    nuke = ReadbackFailureNuke([requested, actual, destination], fail_on_call=5)
    expected = _expected_digest(nuke)

    result = connect_input(
        nuke,
        destination_path="Merge1",
        input_index=0,
        source_path="Read1",
        expected_scene_digest=expected,
    )

    assert result["execution_status"] == "failed"
    assert result["effect_verification"] == "mismatch"
    assert result["readback"]["source"]["full_name"] == "Read2"
    assert result["error"]["code"] == "set_input_returned_false"
    assert result["error"]["details"]["verification_errors"][0]["probe"] == "scene_digest"


def test_connect_input_rejects_stale_digest_before_resolving_or_mutating():
    destination = FakeNode("Merge1", "Merge2", inputs=(None,))
    nuke = FakeNuke([destination])
    stale = copy.deepcopy(_expected_digest(nuke))
    stale["value"] = "0" * 64 if stale["value"] != "0" * 64 else "1" * 64

    result = connect_input(
        nuke,
        destination_path="Merge1",
        input_index=0,
        source_path=None,
        expected_scene_digest=stale,
    )

    assert destination.set_input_calls == []
    assert result["error"]["code"] == "stale_scene_digest"
