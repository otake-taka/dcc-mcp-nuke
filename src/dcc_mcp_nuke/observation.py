"""Bounded, deterministic, read-only observation of a Nuke script."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, TypedDict

DEFAULT_NODE_BOUND = 10_000
MAX_KNOBS_PER_NODE = 4096
TOPOLOGY_RESPONSE_BOUND = 512
MAX_VALUE_DEPTH = 8
MAX_VALUE_ITEMS = 256
MAX_STRING_CHARS = 16_384
ROOT_KNOB_ALLOWLIST = (
    "first_frame",
    "last_frame",
    "fps",
    "format",
    "proxy",
    "colorManagement",
    "OCIO_config",
    "customOCIOConfigPath",
    "workingSpaceLUT",
    "monitorLut",
    "int8Lut",
    "int16Lut",
    "logLut",
    "floatLut",
)


class Digest(TypedDict):
    version: str
    algorithm: str
    value: str
    state: str
    omissions: List[Dict[str, str]]


class ScriptObservation(TypedDict):
    path: str
    first_frame: Any
    last_frame: Any
    selected_nodes: List[str]
    current_frame: Any
    fps: Any
    root: Dict[str, Any]
    modified: Optional[bool]
    selected_node_paths: List[str]
    missing_fields: List[str]
    scene_digest: Digest
    observation_digest: Digest


class GraphObservation(TypedDict):
    node_count: int
    nodes: List[Dict[str, Any]]
    complete: bool
    bound: int
    bounds: Dict[str, int]
    observation_omissions: List[Dict[str, str]]
    scene_digest: Digest


KnobObservation = TypedDict(
    "KnobObservation",
    {
        "node": Dict[str, str],
        "knob": str,
        "value": Any,
        "value_state": str,
        "value_issues": List[Dict[str, Any]],
        "class": str,
        "visible": Optional[bool],
        "enabled": Optional[bool],
        "animated": Optional[bool],
        "expression": bool,
        "linked": bool,
        "array_size": int,
        "enum": List[str],
        "missing_fields": List[str],
    },
)

NodeIdentity = TypedDict("NodeIdentity", {"name": str, "full_name": str, "class": str})
InputObservation = TypedDict(
    "InputObservation",
    {"destination": NodeIdentity, "input_index": int, "source": Optional[NodeIdentity]},
)


class ObservationError(Exception):
    """A public observation failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


class _SafeValue(TypedDict):
    value: Any
    state: str
    issues: List[Dict[str, Any]]


def _type_name(value: Any) -> str:
    value_type = type(value)
    module = getattr(value_type, "__module__", "")
    name = getattr(value_type, "__name__", "unknown")
    return name if module in ("", "builtins") else "{}.{}".format(module, name)


def _safe_value(value: Any, *, path: str = "$", depth: int = 0) -> _SafeValue:
    if value is None or isinstance(value, (bool, int)):
        return {"value": value, "state": "available", "issues": []}
    if isinstance(value, float):
        if math.isfinite(value):
            return {"value": value, "state": "available", "issues": []}
        kind = "nan" if math.isnan(value) else ("positive_infinity" if value > 0 else "negative_infinity")
        return {
            "value": None,
            "state": "non_finite",
            "issues": [{"path": path, "reason": "non_finite", "kind": kind}],
        }
    if isinstance(value, str):
        if len(value) <= MAX_STRING_CHARS:
            return {"value": value, "state": "available", "issues": []}
        encoded = value.encode("utf-8", errors="surrogatepass")
        marker = {
            "preview": value[:MAX_STRING_CHARS],
            "character_count": len(value),
            "sha256": hashlib.sha256(encoded).hexdigest(),
        }
        return {
            "value": marker,
            "state": "truncated",
            "issues": [{"path": path, "reason": "string_limit_exceeded", "bound": MAX_STRING_CHARS}],
        }
    if depth >= MAX_VALUE_DEPTH:
        return {
            "value": None,
            "state": "truncated",
            "issues": [{"path": path, "reason": "depth_limit_exceeded", "bound": MAX_VALUE_DEPTH}],
        }
    if isinstance(value, (list, tuple)):
        items = []
        issues: List[Dict[str, Any]] = []
        states = []
        for index, item in enumerate(value[:MAX_VALUE_ITEMS]):
            safe = _safe_value(item, path="{}[{}]".format(path, index), depth=depth + 1)
            items.append(safe["value"])
            states.append(safe["state"])
            issues.extend(safe["issues"])
        if len(value) > MAX_VALUE_ITEMS:
            states.append("truncated")
            issues.append({"path": path, "reason": "item_limit_exceeded", "bound": MAX_VALUE_ITEMS})
        state = "available" if all(item == "available" for item in states) else "partial"
        return {"value": items, "state": state, "issues": issues}
    if isinstance(value, Mapping):
        output: Dict[str, Any] = {}
        issues = []
        states = []
        keys = sorted(value, key=lambda item: item if isinstance(item, str) else _type_name(item))
        for key in keys[:MAX_VALUE_ITEMS]:
            if not isinstance(key, str):
                states.append("unsupported")
                issues.append({"path": path, "reason": "unsupported_key_type", "type": _type_name(key)})
                continue
            safe = _safe_value(value[key], path="{}.{}".format(path, key), depth=depth + 1)
            output[key] = safe["value"]
            states.append(safe["state"])
            issues.extend(safe["issues"])
        if len(keys) > MAX_VALUE_ITEMS:
            states.append("truncated")
            issues.append({"path": path, "reason": "item_limit_exceeded", "bound": MAX_VALUE_ITEMS})
        state = "available" if all(item == "available" for item in states) else "partial"
        return {"value": output, "state": state, "issues": issues}
    return {
        "value": None,
        "state": "unsupported",
        "issues": [{"path": path, "reason": "unsupported_type", "type": _type_name(value)}],
    }


def _local_name(node: Any) -> str:
    value, available = _optional_call(node, "name")
    if available and isinstance(value, str) and value:
        return value
    raise ObservationError("observation_unavailable", "node name is unavailable", field="node.name")


def _full_name(node: Any) -> str:
    value, available = _optional_call(node, "fullName")
    if available and isinstance(value, str) and value:
        return value
    raise ObservationError("observation_unavailable", "node full name is unavailable", field="node.full_name")


def _root(nuke: Any) -> Any:
    root, available = _optional_call(nuke, "root")
    if not available or root is None:
        raise ObservationError("observation_unavailable", "Root is unavailable", field="root")
    return root


def _bounded_nodes(nuke: Any, root: Any, bound: int) -> List[Any]:
    if not isinstance(bound, int) or isinstance(bound, bool) or bound < 1:
        raise ObservationError("invalid_observation_bound", "observation bound must be a positive integer", bound=bound)
    try:
        enumerated = nuke.allNodes(group=root, recurseGroups=True)
    except Exception:
        raise ObservationError("observation_unavailable", "full Root graph enumeration failed", field="nodes") from None
    nodes = []
    for node in enumerated:
        nodes.append(node)
        if len(nodes) > bound:
            raise ObservationError(
                "observation_limit_exceeded",
                "recursive node count exceeds the observation bound",
                bound=bound,
                observed_at_least=len(nodes),
            )
    return nodes


def _resolve_node(nodes: Sequence[Any], requested_name: str) -> Any:
    exact = [node for node in nodes if _full_name(node) == requested_name]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        matches = sorted(_full_name(node) for node in exact)
        raise ObservationError("ambiguous_node", "node full name is not unique", matches=matches)

    local = [node for node in nodes if _local_name(node) == requested_name]
    if len(local) == 1:
        return local[0]
    if len(local) > 1:
        matches = sorted(_full_name(node) for node in local)
        raise ObservationError("ambiguous_node", "local node name is ambiguous", matches=matches)
    raise ObservationError("node_not_found", "node was not found", node=requested_name)


def _resolve_exact_node(nodes: Sequence[Any], requested_path: str) -> Any:
    exact = [node for node in nodes if _full_name(node) == requested_path]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise ObservationError(
            "ambiguous_node",
            "node full name is not unique",
            matches=sorted(_full_name(node) for node in exact),
        )
    raise ObservationError("node_not_found", "node was not found", node=requested_path)


def _node_identity(node: Any) -> NodeIdentity:
    node_class = _node_class(node)
    if node_class is None:
        raise ObservationError("observation_unavailable", "node class is unavailable", field="node.class")
    return {"name": _local_name(node), "full_name": _full_name(node), "class": node_class}


def _resolve_knob(
    nuke: Any,
    node_name: str,
    knob_name: str,
    *,
    bound: int,
    exact_path: bool,
) -> Tuple[Any, Any]:
    nodes = _bounded_nodes(nuke, _root(nuke), bound)
    node = _resolve_exact_node(nodes, node_name) if exact_path else _resolve_node(nodes, node_name)
    knobs, knobs_available = _optional_call(node, "knobs")
    if not knobs_available or not isinstance(knobs, Mapping) or knob_name not in knobs:
        raise ObservationError("knob_not_found", "knob was not found", node=_full_name(node), knob=knob_name)
    return node, knobs[knob_name]


def _optional_call(target: Any, method_name: str, *args: Any) -> Tuple[Any, bool]:
    method = getattr(target, method_name, None)
    if not callable(method):
        return None, False
    try:
        return method(*args), True
    except Exception:
        return None, False


def _canonical_digest(version: str, payload: Any, *, omissions: Optional[Sequence[Dict[str, str]]] = None) -> Digest:
    sorted_omissions = sorted(
        omissions or (),
        key=lambda item: (
            item.get("node", ""),
            item.get("knob", ""),
            item.get("field", ""),
            item.get("reason", ""),
        ),
    )
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode(
        "utf-8", errors="surrogatepass"
    )
    return {
        "version": version,
        "algorithm": "sha256",
        "value": hashlib.sha256(encoded).hexdigest(),
        "state": "partial" if sorted_omissions else "available",
        "omissions": sorted_omissions,
    }


def _script_path(nuke: Any, missing_fields: List[str]) -> Tuple[str, List[Dict[str, str]]]:
    value, available = _optional_call(nuke, "scriptName")
    if not available or not isinstance(value, str) or not value:
        missing_fields.append("path")
        return "", [{"field": "path", "reason": "script_identity_unavailable"}]
    return value, []


def _knob_value(knobs: Mapping[str, Any], name: str, missing_fields: List[str], field: str) -> Any:
    knob = knobs.get(name)
    if knob is None:
        missing_fields.append(field)
        return None
    value, available = _optional_call(knob, "value")
    if not available:
        missing_fields.append(field)
        return None
    safe = _safe_value(value, path=field)
    if safe["state"] != "available":
        missing_fields.append(field)
    return safe["value"]


def _format_state(root: Any, missing_fields: List[str]) -> Dict[str, Any]:
    nuke_format, available = _optional_call(root, "format")
    fields = {
        "name": ("name", str),
        "width": ("width", int),
        "height": ("height", int),
        "pixel_aspect": ("pixelAspect", (int, float)),
    }
    result: Dict[str, Any] = {}
    for public_name, (method_name, expected_type) in fields.items():
        value, field_available = _optional_call(nuke_format, method_name) if available else (None, False)
        non_finite = isinstance(value, float) and not math.isfinite(value)
        if not field_available or not isinstance(value, expected_type) or isinstance(value, bool) or non_finite:
            missing_fields.append("root.format.{}".format(public_name))
            result[public_name] = None
        else:
            result[public_name] = value
    return result


def _root_state(root: Any, missing_fields: List[str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    raw_knobs, knobs_available = _optional_call(root, "knobs")
    knobs: Mapping[str, Any] = raw_knobs if knobs_available and isinstance(raw_knobs, Mapping) else {}
    if not knobs_available:
        missing_fields.append("root.knobs")

    root_knobs: Dict[str, Any] = {}
    for name in ROOT_KNOB_ALLOWLIST:
        knob = knobs.get(name)
        if knob is None:
            missing_fields.append("root.knobs.{}".format(name))
            continue
        value, available = _optional_call(knob, "value")
        safe = (
            _safe_value(value, path="root.knobs.{}".format(name))
            if available
            else {
                "value": None,
                "state": "unavailable",
                "issues": [{"path": "root.knobs.{}".format(name), "reason": "value_unavailable"}],
            }
        )
        root_knobs[name] = {"value": safe["value"], "state": safe["state"], "issues": safe["issues"]}
        if safe["state"] != "available":
            missing_fields.append("root.knobs.{}".format(name))

    frame_fields = {
        "first_frame": _knob_value(knobs, "first_frame", missing_fields, "first_frame"),
        "last_frame": _knob_value(knobs, "last_frame", missing_fields, "last_frame"),
        "fps": _knob_value(knobs, "fps", missing_fields, "fps"),
    }
    return {"format": _format_state(root, missing_fields), "knobs": root_knobs}, frame_fields


def _persistent_knob_state(knob: Any) -> Dict[str, Any]:
    script_value, script_available = _optional_call(knob, "toScript", False, None)
    if not script_available or not isinstance(script_value, str):
        return {"source": "unavailable", "value": None, "state": "unavailable"}
    safe = _safe_value(script_value)
    return {"source": "to_script_all_views_all_keys", "value": safe["value"], "state": safe["state"]}


def _persistent_knob_map(
    owner: Any, owner_name: str, *, excluded_knobs: Sequence[str]
) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    raw_knobs, available = _optional_call(owner, "knobs")
    if not available or not isinstance(raw_knobs, Mapping):
        return {"__state__": "unavailable"}, [{"node": owner_name, "knob": "", "reason": "knob_collection_unavailable"}]
    if len(raw_knobs) > MAX_KNOBS_PER_NODE:
        raise ObservationError(
            "observation_limit_exceeded",
            "node knob count exceeds the observation bound",
            resource="knobs_per_node",
            node=owner_name,
            bound=MAX_KNOBS_PER_NODE,
            observed_at_least=len(raw_knobs),
        )
    if any(not isinstance(name, str) for name in raw_knobs):
        raise ObservationError(
            "observation_unavailable",
            "node knob names are not strings",
            node=owner_name,
            field="knobs",
        )
    result: Dict[str, Any] = {}
    omissions: List[Dict[str, str]] = []
    for name in sorted(raw_knobs):
        if name in excluded_knobs:
            continue
        state = _persistent_knob_state(raw_knobs[name])
        if state["state"] == "unavailable":
            omissions.append(
                {
                    "node": owner_name,
                    "knob": name,
                    "reason": "persistent_serialization_unavailable",
                }
            )
        result[name] = state
    return result, omissions


def _node_class(node: Any) -> Optional[str]:
    value, available = _optional_call(node, "Class")
    return value if available and isinstance(value, str) else None


def _position(node: Any, missing_fields: List[str]) -> Dict[str, Optional[int]]:
    result: Dict[str, Optional[int]] = {}
    for public_name, method_name in (("x", "xpos"), ("y", "ypos")):
        value, available = _optional_call(node, method_name)
        if not available or not isinstance(value, int) or isinstance(value, bool):
            result[public_name] = None
            missing_fields.append("position.{}".format(public_name))
        else:
            result[public_name] = value
    return result


def _graph_state(
    nodes: Sequence[Any],
) -> Tuple[
    List[Dict[str, Any]],
    List[Dict[str, Any]],
    List[str],
    List[Dict[str, str]],
    List[Dict[str, str]],
    List[Dict[str, str]],
    bool,
]:
    paths = [_full_name(node) for node in nodes]
    seen_paths = set()
    duplicate_paths = set()
    for path in paths:
        if path in seen_paths:
            duplicate_paths.add(path)
        seen_paths.add(path)
    if duplicate_paths:
        raise ObservationError(
            "duplicate_node_full_name", "node full names are not unique", matches=sorted(duplicate_paths)
        )

    outputs: Dict[str, List[Dict[str, Any]]] = {path: [] for path in paths}
    inputs_by_path: Dict[str, List[Dict[str, Any]]] = {}
    response_inputs_by_path: Dict[str, List[Dict[str, Any]]] = {}
    topology_response_omissions: List[Dict[str, str]] = []
    for node, path in zip(nodes, paths):
        input_count, count_available = _optional_call(node, "inputs")
        if not count_available or not isinstance(input_count, int) or isinstance(input_count, bool) or input_count < 0:
            raise ObservationError("topology_unavailable", "node input count is unavailable", node=path)
        slots = []
        for index in range(input_count):
            source, source_available = _optional_call(node, "input", index)
            if not source_available:
                raise ObservationError(
                    "topology_unavailable",
                    "node input slot is unavailable",
                    node=path,
                    input_index=index,
                )
            source_path = _full_name(source) if source is not None else None
            if source_path is not None and source_path not in outputs:
                raise ObservationError(
                    "topology_source_outside_graph",
                    "input source is outside the enumerated Root graph",
                    node=path,
                    input_index=index,
                    source=source_path,
                )
            slots.append({"index": index, "node": source_path})
            if source_path is not None:
                outputs[source_path].append({"node": path, "input_index": index})
        inputs_by_path[path] = slots
        response_inputs_by_path[path] = slots[:TOPOLOGY_RESPONSE_BOUND]
        if len(slots) > TOPOLOGY_RESPONSE_BOUND:
            topology_response_omissions.append({"node": path, "field": "inputs", "reason": "response_bound_exceeded"})

    response_nodes: List[Dict[str, Any]] = []
    digest_nodes: List[Dict[str, Any]] = []
    scene_omissions: List[Dict[str, str]] = []
    selection_omissions: List[Dict[str, str]] = []
    graph_observation_omissions: List[Dict[str, str]] = list(topology_response_omissions)
    selected_paths: List[str] = []
    for node, path in sorted(zip(nodes, paths), key=lambda item: item[1]):
        missing_fields: List[str] = []
        group_path = path.rsplit(".", 1)[0] if "." in path else ""
        all_node_outputs = sorted(outputs[path], key=lambda item: (item["node"], item["input_index"]))
        node_outputs = all_node_outputs[:TOPOLOGY_RESPONSE_BOUND]
        if len(all_node_outputs) > TOPOLOGY_RESPONSE_BOUND:
            missing_fields.append("outputs")
            graph_observation_omissions.append({"node": path, "field": "outputs", "reason": "response_bound_exceeded"})
        if len(inputs_by_path[path]) > TOPOLOGY_RESPONSE_BOUND:
            missing_fields.append("inputs")
        node_class = _node_class(node)
        if node_class is None:
            missing_fields.append("class")
            scene_omissions.append({"node": path, "field": "class", "reason": "class_unavailable"})
        position = _position(node, missing_fields)
        for field in ("x", "y"):
            if position[field] is None:
                scene_omissions.append(
                    {"node": path, "field": "position.{}".format(field), "reason": "position_unavailable"}
                )
        selected_value, selected_available = _optional_call(node, "isSelected")
        selected: Optional[bool]
        if selected_available:
            selected = bool(selected_value)
            if selected:
                selected_paths.append(path)
        else:
            selected = None
            missing_fields.append("selected")
            selection_omissions.append({"node": path, "field": "selected", "reason": "selection_state_unavailable"})
        response_node = {
            "name": _local_name(node),
            "class": node_class,
            "full_name": path,
            "group_path": group_path,
            "selected": selected,
            "position": position,
            "inputs": response_inputs_by_path[path],
            "outputs": node_outputs,
            "missing_fields": sorted(missing_fields),
        }
        response_nodes.append(response_node)
        knob_state, knob_omissions = _persistent_knob_map(node, path, excluded_knobs=("selected",))
        scene_omissions.extend(knob_omissions)
        digest_nodes.append(
            {
                "name": response_node["name"],
                "class": response_node["class"],
                "full_name": path,
                "group_path": group_path,
                "position": response_node["position"],
                "inputs": inputs_by_path[path],
                "outputs": all_node_outputs,
                "knobs": knob_state,
            }
        )
    digest_nodes.sort(key=lambda item: item["full_name"])
    graph_complete = not graph_observation_omissions
    return (
        response_nodes,
        digest_nodes,
        selected_paths,
        scene_omissions,
        selection_omissions,
        graph_observation_omissions,
        graph_complete,
    )


def _legacy_selected_names(nuke: Any, missing_fields: List[str]) -> Tuple[List[str], List[Dict[str, str]]]:
    selected, available = _optional_call(nuke, "selectedNodes")
    if not available or not isinstance(selected, (list, tuple)):
        missing_fields.append("selected_nodes")
        return [], [{"field": "selected_nodes", "reason": "current_group_selection_unavailable"}]
    return [_local_name(node) for node in selected], []


def _snapshot(nuke: Any, bound: int) -> Dict[str, Any]:
    root_object = _root(nuke)
    nodes = _bounded_nodes(nuke, root_object, bound)
    missing_fields: List[str] = []
    path, path_omissions = _script_path(nuke, missing_fields)
    root, frame_fields = _root_state(root_object, missing_fields)
    selected_nodes, legacy_selection_omissions = _legacy_selected_names(nuke, missing_fields)
    (
        response_nodes,
        digest_nodes,
        selected_paths,
        scene_omissions,
        selection_omissions,
        graph_observation_omissions,
        graph_complete,
    ) = _graph_state(nodes)
    persistent_root_knobs, root_omissions = _persistent_knob_map(root_object, "Root", excluded_knobs=("name",))
    scene_omissions.extend(root_omissions)
    persistent_scene = {
        "root": {"knobs": persistent_root_knobs},
        "nodes": digest_nodes,
    }
    return {
        "path": path,
        "root": root,
        "frame_fields": frame_fields,
        "selected_nodes": selected_nodes,
        "selected_paths": selected_paths,
        "nodes": response_nodes,
        "missing_fields": sorted(set(missing_fields)),
        "observation_omissions": [*path_omissions, *legacy_selection_omissions, *selection_omissions],
        "graph_observation_omissions": graph_observation_omissions,
        "graph_complete": graph_complete,
        "scene_digest": _canonical_digest("nuke-scene-v1", persistent_scene, omissions=scene_omissions),
    }


def _boolean_state(knob: Any, method_name: str, *, default: Optional[bool] = None) -> Tuple[Optional[bool], bool]:
    value, available = _optional_call(knob, method_name)
    if not available:
        return default, False
    return bool(value), True


def get_knob(
    nuke: Any,
    node_name: str,
    knob_name: str,
    *,
    bound: int = DEFAULT_NODE_BOUND,
    exact_path: bool = False,
) -> KnobObservation:
    """Read one knob without evaluating arbitrary representations."""
    node, knob = _resolve_knob(nuke, node_name, knob_name, bound=bound, exact_path=exact_path)
    raw_value, value_available = _optional_call(knob, "value")
    safe = (
        _safe_value(raw_value)
        if value_available
        else {"value": None, "state": "unavailable", "issues": [{"path": "$", "reason": "value_unavailable"}]}
    )

    missing_fields = []
    knob_class, class_available = _optional_call(knob, "Class")
    if not class_available or not isinstance(knob_class, str):
        knob_class = _type_name(knob)
        missing_fields.append("class")

    node_class = _node_class(node)
    if node_class is None:
        node_class = ""
        missing_fields.append("node.class")

    visible, visible_available = _boolean_state(knob, "visible")
    enabled, enabled_available = _boolean_state(knob, "enabled")
    animated, animated_available = _boolean_state(knob, "isAnimated", default=False)
    for field, available in (
        ("visible", visible_available),
        ("enabled", enabled_available),
        ("animated", animated_available),
    ):
        if not available:
            missing_fields.append(field)

    array_size, size_available = _optional_call(knob, "arraySize")
    if not size_available or not isinstance(array_size, int) or isinstance(array_size, bool) or array_size < 0:
        array_size = 1
        missing_fields.append("array_size")

    expression = False
    expression_available = hasattr(knob, "hasExpression")
    metadata_scan_size = min(max(1, array_size), MAX_VALUE_ITEMS)
    for index in range(metadata_scan_size):
        expression_value, expression_index_available = _optional_call(knob, "hasExpression", index)
        expression_available = expression_available and expression_index_available
        expression = expression or bool(expression_value)
    if not expression_available:
        missing_fields.append("expression")
    if array_size > MAX_VALUE_ITEMS:
        missing_fields.append("expression")
        safe["issues"].append({"path": "$", "reason": "metadata_scan_limit_exceeded", "bound": MAX_VALUE_ITEMS})

    link_value, linked_available = _optional_call(knob, "getLink")
    linked = bool(link_value) if linked_available else False
    if knob_class == "Link_Knob" and not linked_available:
        missing_fields.append("linked")

    enum_values: List[str] = []
    raw_enum, enum_available = _optional_call(knob, "values")
    if enum_available and isinstance(raw_enum, (list, tuple)):
        for index, value in enumerate(raw_enum[:MAX_VALUE_ITEMS]):
            if isinstance(value, str):
                enum_values.append(value[:MAX_STRING_CHARS])
                if len(value) > MAX_STRING_CHARS:
                    missing_fields.append("enum")
                    safe["issues"].append(
                        {"path": "$.enum", "reason": "string_limit_exceeded", "bound": MAX_STRING_CHARS}
                    )
            else:
                missing_fields.append("enum")
                safe["issues"].append(
                    {
                        "path": "$.enum[{}]".format(index),
                        "reason": "unsupported_enum_entry",
                        "type": _type_name(value),
                    }
                )
        if len(raw_enum) > MAX_VALUE_ITEMS:
            missing_fields.append("enum")
            safe["issues"].append({"path": "$.enum", "reason": "enum_limit_exceeded", "bound": MAX_VALUE_ITEMS})
    elif "Enumeration" in knob_class or "Pulldown" in knob_class:
        missing_fields.append("enum")
        safe["issues"].append({"path": "$.enum", "reason": "enum_unavailable"})

    return {
        "node": {"name": _local_name(node), "full_name": _full_name(node), "class": node_class},
        "knob": knob_name,
        "value": safe["value"],
        "value_state": safe["state"],
        "value_issues": safe["issues"],
        "class": knob_class,
        "visible": visible,
        "enabled": enabled,
        "animated": animated,
        "expression": expression,
        "linked": linked,
        "array_size": array_size,
        "enum": enum_values,
        "missing_fields": sorted(set(missing_fields)),
    }


def resolve_exact_knob(
    nuke: Any, node_path: str, knob_name: str, *, bound: int = DEFAULT_NODE_BOUND
) -> Tuple[Any, Any]:
    """Resolve one raw knob by exact recursive node path for a Nuke-owned operation."""
    return _resolve_knob(nuke, node_path, knob_name, bound=bound, exact_path=True)


def resolve_create_parent(
    nuke: Any,
    parent_path: str,
    desired_node_path: str,
    *,
    bound: int = DEFAULT_NODE_BOUND,
) -> Any:
    """Resolve an exact current creation parent and reject an occupied desired path."""
    root = _root(nuke)
    nodes = _bounded_nodes(nuke, root, bound)
    if any(_full_name(node) == desired_node_path for node in nodes):
        raise ObservationError("node_already_exists", "desired node path already exists", node=desired_node_path)
    parent = root if parent_path == "Root" else _resolve_exact_node(nodes, parent_path)
    if not callable(getattr(parent, "run", None)):
        raise ObservationError("invalid_parent_node", "creation parent is not a Nuke group", node=parent_path)
    return parent


def resolve_exact_connection(
    nuke: Any,
    destination_path: str,
    source_path: Optional[str],
    *,
    bound: int = DEFAULT_NODE_BOUND,
) -> Tuple[Any, Optional[Any]]:
    """Resolve destination and optional source from one exact recursive graph enumeration."""
    nodes = _bounded_nodes(nuke, _root(nuke), bound)
    destination = _resolve_exact_node(nodes, destination_path)
    source = _resolve_exact_node(nodes, source_path) if source_path is not None else None
    return destination, source


def get_node_exact(nuke: Any, node_path: str, *, bound: int = DEFAULT_NODE_BOUND) -> NodeIdentity:
    """Read one current node identity by exact recursive full path."""
    identity, _node = probe_node_exact(nuke, node_path, bound=bound)
    return identity


def probe_node_exact(nuke: Any, node_path: str, *, bound: int = DEFAULT_NODE_BOUND) -> Tuple[NodeIdentity, Any]:
    """Read one exact node identity together with its current raw handle."""
    nodes = _bounded_nodes(nuke, _root(nuke), bound)
    node = _resolve_exact_node(nodes, node_path)
    return _node_identity(node), node


def get_input_exact(
    nuke: Any,
    destination_path: str,
    input_index: int,
    *,
    bound: int = DEFAULT_NODE_BOUND,
) -> InputObservation:
    """Read one input slot from an exact current destination node."""
    readback, _destination, _input_source, _current_source = probe_input_exact(
        nuke, destination_path, input_index, bound=bound
    )
    return readback


def probe_input_exact(
    nuke: Any,
    destination_path: str,
    input_index: int,
    *,
    bound: int = DEFAULT_NODE_BOUND,
) -> Tuple[InputObservation, Any, Optional[Any], Optional[Any]]:
    """Read one exact input relation and retain handles for mutation correlation."""
    nodes = _bounded_nodes(nuke, _root(nuke), bound)
    destination = _resolve_exact_node(nodes, destination_path)
    try:
        source = destination.input(input_index)
    except Exception as exc:
        try:
            cause_message = str(exc)
        except Exception:
            cause_message = "exception message unavailable"
        raise ObservationError(
            "topology_unavailable",
            "destination input slot is unavailable",
            node=destination_path,
            input_index=input_index,
            cause={"exception_type": type(exc).__name__, "message": cause_message[:1_024]},
        ) from None
    source_identity = None
    current_source = None
    if source is not None:
        source_path = _full_name(source)
        current_source = _resolve_exact_node(nodes, source_path)
        source_identity = _node_identity(current_source)
    return (
        {
            "destination": _node_identity(destination),
            "input_index": input_index,
            "source": source_identity,
        },
        destination,
        source,
        current_source,
    )


def get_knob_exact(nuke: Any, node_path: str, knob_name: str, *, bound: int = DEFAULT_NODE_BOUND) -> KnobObservation:
    """Read one knob using exact recursive node-path resolution only."""
    return get_knob(nuke, node_path, knob_name, bound=bound, exact_path=True)


def scene_digest(nuke: Any, *, bound: int = DEFAULT_NODE_BOUND) -> Digest:
    """Compute the current persistent Nuke scene digest."""
    return _snapshot(nuke, bound)["scene_digest"]


def inspect_script(nuke: Any, *, bound: int = DEFAULT_NODE_BOUND) -> ScriptObservation:
    """Return transient script state plus deterministic observation and scene digests."""
    snapshot = _snapshot(nuke, bound)
    current_frame, frame_available = _optional_call(nuke, "frame")
    if not frame_available or not isinstance(current_frame, (int, float)) or isinstance(current_frame, bool):
        current_frame = None
        snapshot["missing_fields"].append("current_frame")
        snapshot["observation_omissions"].append({"field": "current_frame", "reason": "current_frame_unavailable"})
    elif isinstance(current_frame, float) and not math.isfinite(current_frame):
        current_frame = None
        snapshot["missing_fields"].append("current_frame")
        snapshot["observation_omissions"].append({"field": "current_frame", "reason": "current_frame_unavailable"})

    root_object = _root(nuke)
    modified, modified_available = _boolean_state(root_object, "modified", default=False)
    if not modified_available:
        snapshot["missing_fields"].append("modified")
        snapshot["observation_omissions"].append({"field": "modified", "reason": "modified_unavailable"})

    observation_payload = {
        "scene_digest": snapshot["scene_digest"],
        "path": snapshot["path"],
        "current_frame": current_frame,
        "selected_nodes": snapshot["selected_nodes"],
        "selected_node_paths": snapshot["selected_paths"],
        "modified": modified,
    }
    observation_omissions = [*snapshot["scene_digest"]["omissions"], *snapshot["observation_omissions"]]
    return {
        "path": snapshot["path"],
        "first_frame": snapshot["frame_fields"]["first_frame"],
        "last_frame": snapshot["frame_fields"]["last_frame"],
        "selected_nodes": snapshot["selected_nodes"],
        "current_frame": current_frame,
        "fps": snapshot["frame_fields"]["fps"],
        "root": snapshot["root"],
        "modified": modified,
        "selected_node_paths": snapshot["selected_paths"],
        "missing_fields": sorted(set(snapshot["missing_fields"])),
        "scene_digest": snapshot["scene_digest"],
        "observation_digest": _canonical_digest(
            "nuke-observation-v1",
            observation_payload,
            omissions=observation_omissions,
        ),
    }


def list_nodes(nuke: Any, *, bound: int = DEFAULT_NODE_BOUND) -> GraphObservation:
    """Return bounded recursive graph detail plus a complete persistent scene digest."""
    snapshot = _snapshot(nuke, bound)
    return {
        "node_count": len(snapshot["nodes"]),
        "nodes": snapshot["nodes"],
        "complete": snapshot["graph_complete"],
        "bound": bound,
        "bounds": {
            "nodes": bound,
            "knobs_per_node": MAX_KNOBS_PER_NODE,
            "input_slots_per_node": TOPOLOGY_RESPONSE_BOUND,
            "value_items": MAX_VALUE_ITEMS,
            "value_depth": MAX_VALUE_DEPTH,
            "string_chars": MAX_STRING_CHARS,
        },
        "observation_omissions": snapshot["graph_observation_omissions"],
        "scene_digest": snapshot["scene_digest"],
    }
