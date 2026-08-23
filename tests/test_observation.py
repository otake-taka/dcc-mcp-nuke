from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path

import pytest

OBSERVATION = Path(__file__).resolve().parents[1] / "src" / "dcc_mcp_nuke" / "observation.py"
SPEC = importlib.util.spec_from_file_location("dcc_mcp_nuke_observation", OBSERVATION)
assert SPEC is not None and SPEC.loader is not None
observation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(observation)

ObservationError = observation.ObservationError
get_knob = observation.get_knob
inspect_script = observation.inspect_script
list_nodes = observation.list_nodes


class FakeFormat:
    def __init__(self, name="HD_1080", width=1920, height=1080, pixel_aspect=1.0):
        self._name = name
        self._width = width
        self._height = height
        self._pixel_aspect = pixel_aspect

    def name(self):
        return self._name

    def width(self):
        return self._width

    def height(self):
        return self._height

    def pixelAspect(self):
        return self._pixel_aspect


class FakeKnob:
    def __init__(
        self,
        value=None,
        *,
        knob_class="Double_Knob",
        enum=None,
        visible=True,
        enabled=True,
        animated=False,
        expression=False,
        linked=False,
        size=None,
        throws=False,
        script_throws=False,
    ):
        self._value = value
        self._class = knob_class
        self._enum = enum
        self._visible = visible
        self._enabled = enabled
        self._animated = animated
        self._expression = expression
        self._linked = linked
        self._size = size
        self._throws = throws
        self._script_throws = script_throws
        self.to_script_calls = []

    def value(self):
        if self._throws:
            raise RuntimeError("private host detail must not escape")
        return self._value

    def toScript(self, quote, context):
        self.to_script_calls.append((quote, context))
        if self._script_throws:
            raise RuntimeError("persistent serialization unavailable")
        return json.dumps(self._value, sort_keys=True, separators=(",", ":"), allow_nan=True)

    def Class(self):
        return self._class

    def values(self):
        if self._enum is None:
            raise AttributeError("not an enum")
        return self._enum

    def visible(self):
        return self._visible

    def enabled(self):
        return self._enabled

    def isAnimated(self):
        return self._animated

    def hasExpression(self, _index=0):
        return self._expression

    def getLink(self):
        return "Group.source.gain" if self._linked else None

    def arraySize(self):
        if self._size is not None:
            return self._size
        return len(self._value) if isinstance(self._value, (list, tuple)) else 1


class FakeNode:
    def __init__(
        self,
        full_name,
        node_class="NoOp",
        *,
        knobs=None,
        position=(0, 0),
        selected=False,
        full_name_available=True,
        class_available=True,
        position_available=True,
    ):
        self._full_name = full_name
        self._class = node_class
        self._knobs = dict(knobs or {})
        self._position = position
        self._selected = selected
        self._full_name_available = full_name_available
        self._class_available = class_available
        self._position_available = position_available
        self._inputs = []
        self._input_failure = None

    def name(self):
        return self._full_name.rsplit(".", 1)[-1]

    def fullName(self):
        if not self._full_name_available:
            raise RuntimeError("full name unavailable")
        return self._full_name

    def Class(self):
        if not self._class_available:
            raise RuntimeError("class unavailable")
        return self._class

    def isSelected(self):
        if self._selected is None:
            raise RuntimeError("selection unavailable")
        return self._selected

    def knobs(self):
        return self._knobs

    def inputs(self):
        return len(self._inputs)

    def input(self, index):
        if self._input_failure == index:
            raise RuntimeError("input unavailable")
        return self._inputs[index]

    def set_inputs(self, *nodes):
        self._inputs = list(nodes)
        return self

    def xpos(self):
        if not self._position_available:
            raise RuntimeError("position unavailable")
        return self._position[0]

    def ypos(self):
        if not self._position_available:
            raise RuntimeError("position unavailable")
        return self._position[1]


class FakeRoot(FakeNode):
    def __init__(self, *, modified=False, name=""):
        knobs = {
            "name": FakeKnob(name, knob_class="File_Knob"),
            "first_frame": FakeKnob(1001, knob_class="Int_Knob"),
            "last_frame": FakeKnob(1100, knob_class="Int_Knob"),
            "fps": FakeKnob(24.0),
            "colorManagement": FakeKnob("OCIO", knob_class="Enumeration_Knob", enum=["Nuke", "OCIO"]),
            "OCIO_config": FakeKnob("aces_1.3", knob_class="Enumeration_Knob", enum=["custom", "aces_1.3"]),
            "project_directory": FakeKnob("/show/shot"),
        }
        super().__init__("Root", "Root", knobs=knobs)
        self._modified = modified
        self._format = FakeFormat()

    def __getitem__(self, name):
        return self._knobs[name]

    def modified(self):
        return self._modified

    def format(self):
        return self._format


class FakeNuke:
    def __init__(self, nodes, *, path="/show/shot/comp_v001.nk", frame=1042, selected=(), modified=False):
        self._nodes = list(nodes)
        self._path = path
        self._frame = frame
        self._selected = list(selected)
        self._root = FakeRoot(modified=modified, name=path if isinstance(path, str) else "")
        self.all_nodes_calls = []

    def allNodes(self, filter=None, group=None, recurseGroups=False):
        self.all_nodes_calls.append({"filter": filter, "group": group, "recurseGroups": recurseGroups})
        assert filter is None
        assert group is self._root
        assert recurseGroups is True
        return list(self._nodes)

    def selectedNodes(self):
        return list(self._selected)

    def root(self):
        return self._root

    def frame(self):
        return self._frame

    def scriptName(self):
        if self._path is None:
            raise RuntimeError("unsaved")
        return self._path


def _graph(order="forward"):
    read = FakeNode("Read1", "Read", knobs={"file": FakeKnob("plate.%04d.exr")}, position=(10, 20))
    grade_a = FakeNode("LookA.Grade1", "Grade", knobs={"gain": FakeKnob([1.0, 1.1, 1.2, 1.0])})
    grade_b = FakeNode("LookB.Grade1", "Grade", knobs={"gain": FakeKnob([0.9, 0.9, 0.9, 1.0])})
    merge = FakeNode("Merge1", "Merge2", position=(100, 200)).set_inputs(read, None, grade_a)
    viewer = FakeNode("Viewer1", "Viewer").set_inputs(merge, read)
    nodes = [read, grade_a, grade_b, merge, viewer]
    return list(reversed(nodes)) if order == "reverse" else nodes


def test_inspect_script_deepens_existing_contract_for_saved_and_unsaved_scripts():
    graph = _graph()
    graph[1]._selected = True
    saved_nuke = FakeNuke(graph, selected=[graph[1]], modified=True)
    saved = inspect_script(saved_nuke)
    unsaved = inspect_script(FakeNuke(_graph(), path=None))

    assert saved["path"] == "/show/shot/comp_v001.nk"
    assert saved["first_frame"] == 1001
    assert saved["last_frame"] == 1100
    assert saved["selected_nodes"] == ["Grade1"]
    assert saved["current_frame"] == 1042
    assert saved["fps"] == 24.0
    assert saved["modified"] is True
    assert saved["selected_node_paths"] == ["LookA.Grade1"]
    assert saved_nuke.all_nodes_calls == [{"filter": None, "group": saved_nuke.root(), "recurseGroups": True}]
    assert saved["root"]["format"] == {
        "name": "HD_1080",
        "width": 1920,
        "height": 1080,
        "pixel_aspect": 1.0,
    }
    assert saved["root"]["knobs"]["colorManagement"]["value"] == "OCIO"
    assert saved["observation_digest"]["version"] == "nuke-observation-v1"
    assert saved["observation_digest"]["algorithm"] == "sha256"
    assert saved["observation_digest"]["state"] == "available"
    assert saved["observation_digest"]["omissions"] == []
    assert saved["scene_digest"]["state"] == "available"
    assert len(saved["observation_digest"]["value"]) == 64
    assert unsaved["path"] == ""
    assert "path" in unsaved["missing_fields"]
    assert unsaved["observation_digest"]["state"] == "partial"
    assert unsaved["observation_digest"]["omissions"] == [{"field": "path", "reason": "script_identity_unavailable"}]
    assert isinstance(saved["missing_fields"], list)


def test_scene_digest_excludes_root_name_while_observation_digest_tracks_script_identity():
    original = FakeNuke(_graph(), path="/show/shot/comp_v001.nk")
    save_as = FakeNuke(_graph(), path="/show/shot/comp_v002.nk")

    assert original.root().knobs()["name"]._value == "/show/shot/comp_v001.nk"
    assert save_as.root().knobs()["name"]._value == "/show/shot/comp_v002.nk"
    assert list_nodes(original)["scene_digest"] == list_nodes(save_as)["scene_digest"]
    assert inspect_script(original)["observation_digest"] != inspect_script(save_as)["observation_digest"]


def test_empty_script_name_marks_observation_identity_partial():
    result = inspect_script(FakeNuke(_graph(), path=""))

    assert result["path"] == ""
    assert "path" in result["missing_fields"]
    assert result["observation_digest"]["state"] == "partial"
    assert result["observation_digest"]["omissions"] == [{"field": "path", "reason": "script_identity_unavailable"}]


def test_list_nodes_preserves_null_input_holes_and_derives_fanout_with_input_indices():
    nodes = _graph()
    nodes[3]._selected = True
    result = list_nodes(FakeNuke(nodes, selected=[nodes[3]]), bound=5)
    by_path = {node["full_name"]: node for node in result["nodes"]}

    assert result["node_count"] == 5
    assert result["complete"] is True
    assert result["bound"] == 5
    assert result["bounds"]["knobs_per_node"] == 4096
    assert by_path["LookA.Grade1"]["name"] == "Grade1"
    assert by_path["LookA.Grade1"]["class"] == "Grade"
    assert by_path["LookA.Grade1"]["group_path"] == "LookA"
    assert by_path["Merge1"]["selected"] is True
    assert by_path["Merge1"]["position"] == {"x": 100, "y": 200}
    assert by_path["Merge1"]["inputs"] == [
        {"index": 0, "node": "Read1"},
        {"index": 1, "node": None},
        {"index": 2, "node": "LookA.Grade1"},
    ]
    assert by_path["Read1"]["outputs"] == [
        {"node": "Merge1", "input_index": 0},
        {"node": "Viewer1", "input_index": 1},
    ]


def test_digests_do_not_depend_on_nuke_enumeration_order():
    forward = FakeNuke(_graph("forward"))
    reverse = FakeNuke(_graph("reverse"))

    assert list_nodes(forward)["scene_digest"] == list_nodes(reverse)["scene_digest"]
    assert inspect_script(forward)["observation_digest"] == inspect_script(reverse)["observation_digest"]


def test_response_nodes_are_sorted_but_legacy_selected_names_keep_current_group_order():
    nodes = _graph("reverse")
    nodes[1]._selected = True
    nodes[3]._selected = True
    nuke = FakeNuke(nodes, selected=[nodes[3], nodes[1]])

    graph = list_nodes(nuke)
    script = inspect_script(nuke)

    assert [node["full_name"] for node in graph["nodes"]] == sorted(node.fullName() for node in nodes)
    assert script["selected_nodes"] == [nodes[3].name(), nodes[1].name()]
    assert script["selected_node_paths"] == sorted([nodes[1].fullName(), nodes[3].fullName()])


def test_bound_exceed_is_structured_failure_without_partial_success():
    with pytest.raises(ObservationError) as raised:
        list_nodes(FakeNuke(_graph()), bound=4)

    assert raised.value.code == "observation_limit_exceeded"
    assert raised.value.details == {"bound": 4, "observed_at_least": 5}


def test_scene_digest_excludes_frame_selection_and_modified_but_tracks_persistent_changes():
    baseline_graph = _graph()
    baseline_graph[0]._selected = True
    transient_graph = _graph()
    transient_graph[1]._selected = True
    baseline_nuke = FakeNuke(
        baseline_graph,
        path="/show/shot/comp_v001.nk",
        frame=1001,
        selected=[baseline_graph[0]],
        modified=False,
    )
    transient_nuke = FakeNuke(
        transient_graph,
        path="/show/shot/comp_copy.nk",
        frame=1002,
        selected=[transient_graph[1]],
        modified=True,
    )

    baseline_scene = list_nodes(baseline_nuke)["scene_digest"]
    transient_scene = list_nodes(transient_nuke)["scene_digest"]
    baseline_observation = inspect_script(baseline_nuke)["observation_digest"]
    transient_observation = inspect_script(transient_nuke)["observation_digest"]

    assert baseline_scene == transient_scene
    assert baseline_observation != transient_observation

    baseline_graph[0].knobs()["file"]._value = "plate_v002.%04d.exr"
    changed_scene = list_nodes(FakeNuke(baseline_graph))["scene_digest"]
    assert changed_scene != baseline_scene


def test_scene_digest_excludes_selected_knob_and_serializes_all_other_node_and_root_knobs_contextless():
    selected_knob = FakeKnob(False, knob_class="Boolean_Knob")
    custom_knob = FakeKnob("persistent")
    node = FakeNode("Node1", knobs={"selected": selected_knob, "custom": custom_knob})
    nuke = FakeNuke([node])
    baseline = list_nodes(nuke)["scene_digest"]

    assert selected_knob.to_script_calls == []
    assert custom_knob.to_script_calls == [(False, None)]
    assert all(call == (False, None) for knob in nuke.root().knobs().values() for call in knob.to_script_calls)

    selected_knob._value = True
    assert list_nodes(nuke)["scene_digest"] == baseline

    nuke.root().knobs()["project_directory"]._value = "/show/other"
    assert list_nodes(nuke)["scene_digest"] != baseline


def test_scene_digest_tracks_root_and_topology_changes():
    graph = _graph()
    baseline_nuke = FakeNuke(graph)
    baseline = list_nodes(baseline_nuke)["scene_digest"]

    root_changed = FakeNuke(_graph())
    root_changed.root().knobs()["fps"]._value = 25.0
    assert list_nodes(root_changed)["scene_digest"] != baseline

    topology_changed = FakeNuke(_graph())
    topology_changed._nodes[-1].set_inputs(topology_changed._nodes[3], None)
    assert list_nodes(topology_changed)["scene_digest"] != baseline


def test_scene_digest_is_partial_without_failing_graph_when_persistent_knob_serialization_is_unavailable():
    node = FakeNode("AnimatedNode", knobs={"animated_value": FakeKnob(1.0, script_throws=True)})

    graph = list_nodes(FakeNuke([node]))
    observation = inspect_script(FakeNuke([node]))

    expected_omission = {
        "node": "AnimatedNode",
        "knob": "animated_value",
        "reason": "persistent_serialization_unavailable",
    }
    assert graph["complete"] is True
    assert graph["node_count"] == 1
    assert graph["scene_digest"]["state"] == "partial"
    assert graph["scene_digest"]["omissions"] == [expected_omission]
    assert len(graph["scene_digest"]["value"]) == 64
    assert observation["scene_digest"]["state"] == "partial"
    assert observation["observation_digest"]["state"] == "partial"
    assert observation["observation_digest"]["omissions"] == [expected_omission]


def test_root_persistent_serialization_failure_is_partial_with_exact_omission():
    nuke = FakeNuke(_graph())
    nuke.root().knobs()["project_directory"]._script_throws = True

    result = list_nodes(nuke)

    assert result["complete"] is True
    assert result["scene_digest"]["state"] == "partial"
    assert result["scene_digest"]["omissions"] == [
        {"node": "Root", "knob": "project_directory", "reason": "persistent_serialization_unavailable"}
    ]


def test_selection_unavailable_is_visible_without_polluting_scene_digest():
    node = FakeNode("Node1", selected=None)
    nuke = FakeNuke([node])

    graph = list_nodes(nuke)
    script = inspect_script(nuke)

    assert graph["nodes"][0]["selected"] is None
    assert "selected" in graph["nodes"][0]["missing_fields"]
    assert graph["scene_digest"]["state"] == "available"
    assert script["observation_digest"]["state"] == "partial"
    assert script["observation_digest"]["omissions"] == [
        {"node": "Node1", "field": "selected", "reason": "selection_state_unavailable"}
    ]


def test_full_name_unavailable_is_structured_failure_not_local_name_fallback():
    with pytest.raises(ObservationError) as raised:
        list_nodes(FakeNuke([FakeNode("Node1", full_name_available=False)]))

    assert raised.value.code == "observation_unavailable"
    assert raised.value.details == {"field": "node.full_name"}


def test_class_and_position_unavailable_make_scene_digest_partial():
    node = FakeNode("Node1", class_available=False, position_available=False)

    result = list_nodes(FakeNuke([node]))

    assert result["nodes"][0]["class"] is None
    assert result["nodes"][0]["position"] == {"x": None, "y": None}
    assert result["scene_digest"]["state"] == "partial"
    assert result["scene_digest"]["omissions"] == [
        {"node": "Node1", "field": "class", "reason": "class_unavailable"},
        {"node": "Node1", "field": "position.x", "reason": "position_unavailable"},
        {"node": "Node1", "field": "position.y", "reason": "position_unavailable"},
    ]


def test_topology_read_failure_is_structured_failure():
    node = FakeNode("Broken").set_inputs(None)
    node._input_failure = 0

    with pytest.raises(ObservationError) as raised:
        list_nodes(FakeNuke([node]))

    assert raised.value.code == "topology_unavailable"
    assert raised.value.details == {"node": "Broken", "input_index": 0}


def test_topology_input_count_failure_is_structured_failure():
    class BrokenInputsNode(FakeNode):
        def inputs(self):
            raise RuntimeError("input count unavailable")

    with pytest.raises(ObservationError) as raised:
        list_nodes(FakeNuke([BrokenInputsNode("Broken")]))

    assert raised.value.code == "topology_unavailable"
    assert raised.value.details == {"node": "Broken"}


def test_topology_source_outside_full_root_graph_is_structured_failure():
    external = FakeNode("External")
    node = FakeNode("Inside").set_inputs(external)

    with pytest.raises(ObservationError) as raised:
        list_nodes(FakeNuke([node]))

    assert raised.value.code == "topology_source_outside_graph"
    assert raised.value.details == {"node": "Inside", "input_index": 0, "source": "External"}


def test_per_node_knob_bound_fails_without_partial_graph_but_topology_response_truncates():
    knob_bound = 4096
    knobs = {"knob_{}".format(index): FakeKnob(index) for index in range(knob_bound + 1)}
    with pytest.raises(ObservationError) as knob_limit:
        list_nodes(FakeNuke([FakeNode("ManyKnobs", knobs=knobs)]))

    input_bound = 512
    many_inputs = FakeNode("ManyInputs").set_inputs(*([None] * (input_bound + 1)))
    large_topology = list_nodes(FakeNuke([many_inputs]))

    assert knob_limit.value.code == "observation_limit_exceeded"
    assert knob_limit.value.details == {
        "resource": "knobs_per_node",
        "node": "ManyKnobs",
        "bound": knob_bound,
        "observed_at_least": knob_bound + 1,
    }
    assert large_topology["scene_digest"]["state"] == "available"
    assert large_topology["complete"] is False
    assert len(large_topology["nodes"][0]["inputs"]) == input_bound
    assert "inputs" in large_topology["nodes"][0]["missing_fields"]
    assert large_topology["observation_omissions"] == [
        {"node": "ManyInputs", "field": "inputs", "reason": "response_bound_exceeded"}
    ]
    assert inspect_script(FakeNuke([many_inputs]))["observation_digest"]["state"] == "available"


def test_scene_digest_includes_connections_beyond_the_topology_response_bound():
    input_bound = 512
    source_a = FakeNode("Read1", "Read")
    destination_a = FakeNode("Merge1", "Merge2").set_inputs(*([None] * input_bound), source_a)
    source_b = FakeNode("Read1", "Read")
    destination_b = FakeNode("Merge1", "Merge2").set_inputs(*([None] * (input_bound + 1)))

    connected = list_nodes(FakeNuke([source_a, destination_a]))
    disconnected = list_nodes(FakeNuke([source_b, destination_b]))
    connected_destination = next(node for node in connected["nodes"] if node["full_name"] == "Merge1")
    disconnected_destination = next(node for node in disconnected["nodes"] if node["full_name"] == "Merge1")

    assert connected_destination["inputs"] == disconnected_destination["inputs"]
    assert connected["scene_digest"]["state"] == "available"
    assert disconnected["scene_digest"]["state"] == "available"
    assert connected["scene_digest"] != disconnected["scene_digest"]


@pytest.mark.parametrize(
    ("knob", "expected_state", "expected_value"),
    [
        (FakeKnob(2.5), "available", 2.5),
        (FakeKnob([1.0, 2.0, 3.0], size=3), "available", [1.0, 2.0, 3.0]),
        (
            FakeKnob("ACEScg", knob_class="Enumeration_Knob", enum=["linear", "ACEScg"]),
            "available",
            "ACEScg",
        ),
        (FakeKnob(object()), "unsupported", None),
        (FakeKnob(throws=True), "unavailable", None),
        (FakeKnob(math.nan), "non_finite", None),
        (FakeKnob(math.inf), "non_finite", None),
    ],
)
def test_get_knob_returns_bounded_json_safe_value_and_state(knob, expected_state, expected_value):
    node = FakeNode("Group.Node", knobs={"value": knob})

    result = get_knob(FakeNuke([node]), "Group.Node", "value")

    assert result["node"] == {"name": "Node", "full_name": "Group.Node", "class": "NoOp"}
    assert result["knob"] == "value"
    assert result["value_state"] == expected_state
    assert result["value"] == expected_value
    assert result["class"] == knob.Class()
    assert result["visible"] is True
    assert result["enabled"] is True
    assert result["animated"] is False
    assert result["expression"] is False
    assert result["linked"] is False
    assert result["array_size"] == knob.arraySize()
    assert result["enum"] == ([] if knob._enum is None else knob._enum)
    assert "private host detail" not in str(result)
    assert "object at 0x" not in str(result)


def test_get_knob_prefers_full_name_and_rejects_ambiguous_local_name():
    left = FakeNode("Left.Grade1", knobs={"gain": FakeKnob(1.0)})
    right = FakeNode("Right.Grade1", knobs={"gain": FakeKnob(2.0)})
    nuke = FakeNuke([left, right])

    assert get_knob(nuke, "Left.Grade1", "gain")["value"] == 1.0
    with pytest.raises(ObservationError) as ambiguous:
        get_knob(nuke, "Grade1", "gain")
    with pytest.raises(ObservationError) as missing_node:
        get_knob(nuke, "Missing", "gain")
    with pytest.raises(ObservationError) as missing_knob:
        get_knob(nuke, "Left.Grade1", "missing")

    assert ambiguous.value.code == "ambiguous_node"
    assert ambiguous.value.details["matches"] == ["Left.Grade1", "Right.Grade1"]
    assert missing_node.value.code == "node_not_found"
    assert missing_knob.value.code == "knob_not_found"


def test_get_knob_makes_value_enum_and_metadata_bounds_visible():
    knob = FakeKnob(
        list(range(300)),
        enum=["item_{}".format(index) for index in range(300)],
        animated=True,
        expression=True,
        linked=True,
        size=300,
    )
    node = FakeNode("ArrayNode", knobs={"channels": knob})

    result = get_knob(FakeNuke([node]), "ArrayNode", "channels")

    assert result["value_state"] == "partial"
    assert len(result["value"]) == 256
    assert len(result["enum"]) == 256
    assert result["animated"] is True
    assert result["expression"] is True
    assert result["linked"] is True
    assert {issue["reason"] for issue in result["value_issues"]} >= {
        "item_limit_exceeded",
        "enum_limit_exceeded",
        "metadata_scan_limit_exceeded",
    }
    assert {"enum", "expression"} <= set(result["missing_fields"])
    assert "linked" not in result["missing_fields"]


def test_get_knob_uses_zero_argument_link_knob_shape_and_exposes_unsupported_enum_entries():
    link = FakeKnob("source", knob_class="Link_Knob", linked=True)
    enum = FakeKnob("first", knob_class="Enumeration_Knob", enum=["first", object(), 3])
    node = FakeNode("Node1", knobs={"link": link, "enum": enum})
    nuke = FakeNuke([node])

    link_result = get_knob(nuke, "Node1", "link")
    enum_result = get_knob(nuke, "Node1", "enum")

    assert link_result["linked"] is True
    assert "linked" not in link_result["missing_fields"]
    assert enum_result["enum"] == ["first"]
    assert "enum" in enum_result["missing_fields"]
    assert [issue for issue in enum_result["value_issues"] if issue["reason"] == "unsupported_enum_entry"] == [
        {"path": "$.enum[1]", "reason": "unsupported_enum_entry", "type": "object"},
        {"path": "$.enum[2]", "reason": "unsupported_enum_entry", "type": "int"},
    ]
