"""Typed, preconditioned Nuke graph mutations."""

from __future__ import annotations

import math
import string
from typing import Any, Mapping, Optional

from dcc_mcp_nuke.observation import (
    ObservationError,
    get_knob_exact,
    probe_input_exact,
    probe_node_exact,
    resolve_create_parent,
    resolve_exact_connection,
    resolve_exact_knob,
    scene_digest,
)

_DIGEST_KEYS = {"version", "algorithm", "value", "state", "omissions"}
MAX_EXCEPTION_MESSAGE_CHARS = 1_024


def _typed_equal(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, float):
        if left == 0.0 and right == 0.0:
            return math.copysign(1.0, left) == math.copysign(1.0, right)
        return left == right
    if isinstance(left, list):
        return len(left) == len(right) and all(_typed_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_typed_equal(left[key], right[key]) for key in left)
    return left == right


def _result(
    *,
    execution_status: str,
    effect_verification: str,
    before_scene_digest: Any = None,
    after_scene_digest: Any = None,
    readback: Any = None,
    mutation_may_have_completed: bool,
    retry_safe: bool,
    error: Any = None,
) -> dict[str, Any]:
    return {
        "execution_status": execution_status,
        "effect_verification": effect_verification,
        "before_scene_digest": before_scene_digest,
        "after_scene_digest": after_scene_digest,
        "readback": readback,
        "mutation_may_have_completed": mutation_may_have_completed,
        "retry_safe": retry_safe,
        "error": error,
    }


def _error(phase: str, code: str, **details: Any) -> dict[str, Any]:
    return {"phase": phase, "code": code, "details": details}


def _reject(code: str, *, before: Any = None, **details: Any) -> dict[str, Any]:
    return _result(
        execution_status="rejected",
        effect_verification="ambiguous",
        before_scene_digest=before,
        mutation_may_have_completed=False,
        retry_safe=True,
        error=_error("precondition", code, **details),
    )


def _is_json_safe(value: Any) -> bool:
    if value is None or type(value) in (bool, int, str):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_is_json_safe(item) for item in value)
    if type(value) is dict:
        return all(type(key) is str and _is_json_safe(item) for key, item in value.items())
    return False


def _valid_expected_digest(value: Any) -> bool:
    if not isinstance(value, Mapping) or set(value) != _DIGEST_KEYS:
        return False
    digest_value = value.get("value")
    return (
        value.get("version") == "nuke-scene-v1"
        and value.get("algorithm") == "sha256"
        and type(digest_value) is str
        and len(digest_value) == 64
        and all(character in string.hexdigits.lower() for character in digest_value)
        and value.get("state") == "available"
        and value.get("omissions") == []
    )


def _exception_details(exc: Exception) -> dict[str, str]:
    try:
        message = str(exc)
    except Exception:
        message = "exception message unavailable"
    return {
        "exception_type": type(exc).__name__,
        "message": message[:MAX_EXCEPTION_MESSAGE_CHARS],
    }


def _observation_details(exc: ObservationError) -> dict[str, Any]:
    return {**exc.details, "observation_code": exc.code, **_exception_details(exc)}


def _same_node_handle(left: Any, right: Any) -> bool:
    if left is right:
        return True
    try:
        equal = left == right
    except Exception:
        return False
    return type(equal) is bool and equal


def set_knob(
    nuke: Any,
    *,
    node_path: str,
    knob_name: str,
    value: Any,
    expected_scene_digest: Mapping[str, Any],
    component_index: Optional[int] = None,
) -> dict[str, Any]:
    """Set one exact Nuke knob value and verify it before returning."""
    if not _valid_expected_digest(expected_scene_digest):
        return _reject("invalid_expected_scene_digest")
    if type(node_path) is not str or not node_path:
        return _reject("invalid_node_path")
    if type(knob_name) is not str or not knob_name:
        return _reject("invalid_knob_name")
    if not _is_json_safe(value):
        return _reject("invalid_knob_value")
    if component_index is not None and (type(component_index) is not int or component_index < 0):
        return _reject("invalid_component_index")

    try:
        before = scene_digest(nuke)
    except ObservationError as exc:
        return _reject("scene_digest_unavailable", **_observation_details(exc))
    except Exception as exc:
        return _reject("scene_digest_unavailable", **_exception_details(exc))
    if before["state"] != "available" or before["omissions"]:
        return _reject("current_scene_digest_partial", before=before, omissions=before["omissions"])
    if before != expected_scene_digest:
        return _reject("stale_scene_digest", before=before)

    try:
        _node, knob = resolve_exact_knob(nuke, node_path, knob_name)
    except ObservationError as exc:
        return _reject(exc.code, before=before, **_observation_details(exc))
    except Exception as exc:
        return _reject("knob_resolution_failed", before=before, **_exception_details(exc))

    mutation_error = None
    try:
        if component_index is None:
            knob.setValue(value)
        else:
            knob.setValue(value, component_index)
    except Exception as exc:
        mutation_error = _error("mutation", "set_value_failed", **_exception_details(exc))

    readback = None
    verification_errors = []
    try:
        readback = get_knob_exact(nuke, node_path, knob_name)
    except ObservationError as exc:
        verification_errors.append({"probe": "readback", **_observation_details(exc)})
    except Exception as exc:
        verification_errors.append({"probe": "readback", **_exception_details(exc)})

    after = None
    try:
        after = scene_digest(nuke)
    except ObservationError as exc:
        verification_errors.append({"probe": "scene_digest", **_observation_details(exc)})
    except Exception as exc:
        verification_errors.append({"probe": "scene_digest", **_exception_details(exc)})

    effect = "ambiguous"
    if readback is not None and readback["value_state"] == "available":
        observed = readback["value"]
        if component_index is not None:
            if isinstance(observed, list) and component_index < len(observed):
                observed = observed[component_index]
            else:
                verification_errors.append(
                    {
                        "probe": "readback",
                        "reason": "component_unavailable",
                        "message": "requested component was unavailable in knob readback",
                    }
                )
                observed = None
        if not verification_errors:
            effect = "verified" if _typed_equal(observed, value) else "mismatch"
    elif readback is not None:
        verification_errors.append(
            {
                "probe": "readback",
                "value_state": readback["value_state"],
                "message": "Nuke knob value readback was unavailable",
            }
        )

    error = mutation_error
    if error is not None and verification_errors:
        error["details"]["verification_errors"] = verification_errors
    elif error is None and verification_errors:
        failed_probes = {item["probe"] for item in verification_errors}
        if failed_probes == {"readback"}:
            code = "readback_unavailable"
        elif failed_probes == {"scene_digest"}:
            code = "after_scene_digest_unavailable"
        else:
            code = "verification_failed"
        error = _error("verification", code, errors=verification_errors)

    return _result(
        execution_status="failed" if error is not None else "completed",
        effect_verification=effect,
        before_scene_digest=before,
        after_scene_digest=after,
        readback=readback,
        mutation_may_have_completed=True,
        retry_safe=False,
        error=error,
    )


def create_node(
    nuke: Any,
    *,
    node_class: str,
    node_name: str,
    parent_path: str,
    expected_scene_digest: Mapping[str, Any],
) -> dict[str, Any]:
    """Create one arbitrary Nuke node under an exact parent and verify its identity."""
    if not _valid_expected_digest(expected_scene_digest):
        return _reject("invalid_expected_scene_digest")
    if type(node_class) is not str or not node_class:
        return _reject("invalid_node_class")
    if type(node_name) is not str or not node_name or "." in node_name:
        return _reject("invalid_node_name")
    if type(parent_path) is not str or not parent_path:
        return _reject("invalid_parent_path")

    try:
        before = scene_digest(nuke)
    except ObservationError as exc:
        return _reject("scene_digest_unavailable", **_observation_details(exc))
    except Exception as exc:
        return _reject("scene_digest_unavailable", **_exception_details(exc))
    if before["state"] != "available" or before["omissions"]:
        return _reject("current_scene_digest_partial", before=before, omissions=before["omissions"])
    if before != expected_scene_digest:
        return _reject("stale_scene_digest", before=before)

    desired_path = node_name if parent_path == "Root" else "{}.{}".format(parent_path, node_name)
    try:
        parent = resolve_create_parent(nuke, parent_path, desired_path)
    except ObservationError as exc:
        return _reject(exc.code, before=before, **_observation_details(exc))
    except Exception as exc:
        return _reject("parent_resolution_failed", before=before, **_exception_details(exc))

    mutation_error = None
    created = None
    callback_started = False

    def _create_in_parent() -> Any:
        nonlocal callback_started, created
        callback_started = True
        created = nuke.createNode(node_class, inpanel=False)
        created.setName(node_name)
        return created

    try:
        parent.run(_create_in_parent)
    except Exception as exc:
        mutation_error = _error("mutation", "create_node_failed", **_exception_details(exc))

    readback = None
    current_created = None
    verification_errors = []
    try:
        readback, current_created = probe_node_exact(nuke, desired_path)
    except ObservationError as exc:
        verification_errors.append({"probe": "readback", **_observation_details(exc)})
    except Exception as exc:
        verification_errors.append({"probe": "readback", **_exception_details(exc)})

    after = None
    try:
        after = scene_digest(nuke)
    except ObservationError as exc:
        verification_errors.append({"probe": "scene_digest", **_observation_details(exc)})
    except Exception as exc:
        verification_errors.append({"probe": "scene_digest", **_exception_details(exc)})

    effect = "ambiguous"
    if readback is not None:
        logical_match = (
            readback["full_name"] == desired_path and readback["name"] == node_name and readback["class"] == node_class
        )
        effect = "verified" if logical_match else "mismatch"
        if created is None or not _same_node_handle(created, current_created):
            verification_errors.append(
                {
                    "probe": "readback",
                    "code": "handle_identity_drift",
                    "message": "created node handle does not match the current exact node",
                }
            )
            if logical_match:
                effect = "ambiguous"
        if logical_match and any(item["probe"] == "scene_digest" for item in verification_errors):
            effect = "ambiguous"

    error = _combine_mutation_and_verification_errors(mutation_error, verification_errors)
    return _result(
        execution_status="failed" if error is not None else "completed",
        effect_verification=effect,
        before_scene_digest=before,
        after_scene_digest=after,
        readback=readback,
        mutation_may_have_completed=callback_started,
        retry_safe=not callback_started,
        error=error,
    )


def delete_node(
    nuke: Any,
    *,
    node_path: str,
    expected_node_identity: Mapping[str, Any],
    expected_scene_digest: Mapping[str, Any],
) -> dict[str, Any]:
    """Delete one exact current Nuke node and verify that exact path is absent."""
    if not _valid_expected_digest(expected_scene_digest):
        return _reject("invalid_expected_scene_digest")
    if type(node_path) is not str or not node_path:
        return _reject("invalid_node_path")
    if node_path == "Root":
        return _reject("root_delete_forbidden")
    if (
        not isinstance(expected_node_identity, Mapping)
        or set(expected_node_identity) != {"name", "full_name", "class"}
        or any(
            type(expected_node_identity[field]) is not str or not expected_node_identity[field]
            for field in expected_node_identity
        )
    ):
        return _reject("invalid_expected_node_identity")
    if expected_node_identity["full_name"] != node_path:
        return _reject("expected_node_path_mismatch")

    try:
        before = scene_digest(nuke)
    except ObservationError as exc:
        return _reject("scene_digest_unavailable", **_observation_details(exc))
    except Exception as exc:
        return _reject("scene_digest_unavailable", **_exception_details(exc))
    if before["state"] != "available" or before["omissions"]:
        return _reject("current_scene_digest_partial", before=before, omissions=before["omissions"])
    if before != expected_scene_digest:
        return _reject("stale_scene_digest", before=before)

    try:
        current_identity, current_node = probe_node_exact(nuke, node_path)
    except ObservationError as exc:
        return _reject(exc.code, before=before, **_observation_details(exc))
    except Exception as exc:
        return _reject("node_resolution_failed", before=before, **_exception_details(exc))
    if not _typed_equal(current_identity, dict(expected_node_identity)):
        return _result(
            execution_status="rejected",
            effect_verification="ambiguous",
            before_scene_digest=before,
            readback={**current_identity, "state": "present"},
            mutation_may_have_completed=False,
            retry_safe=True,
            error=_error("precondition", "stale_node_identity"),
        )

    try:
        delete_callable = nuke.delete
    except Exception as exc:
        return _reject(
            "delete_capability_unavailable",
            before=before,
            field="delete",
            **_exception_details(exc),
        )
    if not callable(delete_callable):
        return _reject(
            "delete_capability_unavailable",
            before=before,
            field="delete",
            observed_type=type(delete_callable).__name__,
        )

    mutation_error = None
    mutation_started = False
    try:
        mutation_started = True
        delete_callable(current_node)
    except Exception as exc:
        mutation_error = _error("mutation", "delete_node_failed", **_exception_details(exc))

    readback = None
    verification_errors = []
    path_absent = False
    try:
        remaining_identity, remaining_node = probe_node_exact(nuke, node_path)
        same_handle = _same_node_handle(current_node, remaining_node)
        readback = {**remaining_identity, "state": "present"}
        verification_errors.append(
            {
                "probe": "readback",
                "code": "node_still_present" if same_handle else "handle_identity_drift",
                "message": (
                    "the exact node remains after deletion"
                    if same_handle
                    else "the exact path now resolves to a different node handle"
                ),
            }
        )
    except ObservationError as exc:
        if exc.code == "node_not_found":
            path_absent = True
            readback = {"node_path": node_path, "state": "absent"}
        else:
            verification_errors.append({"probe": "readback", **_observation_details(exc)})
    except Exception as exc:
        verification_errors.append({"probe": "readback", **_exception_details(exc)})

    after = None
    try:
        after = scene_digest(nuke)
        if after["state"] != "available" or after["omissions"]:
            verification_errors.append(
                {
                    "probe": "scene_digest",
                    "code": "after_scene_digest_partial",
                    "omissions": after["omissions"],
                }
            )
    except ObservationError as exc:
        verification_errors.append({"probe": "scene_digest", **_observation_details(exc)})
    except Exception as exc:
        verification_errors.append({"probe": "scene_digest", **_exception_details(exc)})

    if path_absent:
        effect = "ambiguous" if verification_errors else "verified"
    elif readback is not None:
        effect = "mismatch"
    else:
        effect = "ambiguous"

    error = _combine_mutation_and_verification_errors(mutation_error, verification_errors)
    return _result(
        execution_status="failed" if error is not None else "completed",
        effect_verification=effect,
        before_scene_digest=before,
        after_scene_digest=after,
        readback=readback,
        mutation_may_have_completed=mutation_started,
        retry_safe=not mutation_started,
        error=error,
    )


def connect_input(
    nuke: Any,
    *,
    destination_path: str,
    input_index: int,
    source_path: Optional[str],
    expected_scene_digest: Mapping[str, Any],
) -> dict[str, Any]:
    """Connect or disconnect one host-capable input slot and verify the actual source."""
    if not _valid_expected_digest(expected_scene_digest):
        return _reject("invalid_expected_scene_digest")
    if type(destination_path) is not str or not destination_path:
        return _reject("invalid_destination_path")
    if type(input_index) is not int or input_index < 0:
        return _reject("invalid_input_index")
    if source_path is not None and (type(source_path) is not str or not source_path):
        return _reject("invalid_source_path")

    try:
        before = scene_digest(nuke)
    except ObservationError as exc:
        return _reject("scene_digest_unavailable", **_observation_details(exc))
    except Exception as exc:
        return _reject("scene_digest_unavailable", **_exception_details(exc))
    if before["state"] != "available" or before["omissions"]:
        return _reject("current_scene_digest_partial", before=before, omissions=before["omissions"])
    if before != expected_scene_digest:
        return _reject("stale_scene_digest", before=before)

    try:
        destination, source = resolve_exact_connection(nuke, destination_path, source_path)
    except ObservationError as exc:
        return _reject(exc.code, before=before, **_observation_details(exc))
    except Exception as exc:
        return _reject("connection_resolution_failed", before=before, **_exception_details(exc))

    maximum_method = getattr(destination, "maximumInputs", None)
    if not callable(maximum_method):
        maximum_method = getattr(destination, "maxInputs", None)
    if not callable(maximum_method):
        return _reject("input_capability_unavailable", before=before, field="maximumInputs")
    try:
        maximum_inputs = maximum_method()
    except Exception as exc:
        return _reject("input_capability_unavailable", before=before, field="maximumInputs", **_exception_details(exc))
    if type(maximum_inputs) is not int or maximum_inputs < 0:
        return _reject(
            "input_capability_unavailable",
            before=before,
            field="maximumInputs",
            observed_type=type(maximum_inputs).__name__,
        )
    if input_index >= maximum_inputs:
        return _reject(
            "input_index_out_of_range",
            before=before,
            input_index=input_index,
            maximum_inputs=maximum_inputs,
        )

    can_set_input = getattr(destination, "canSetInput", None)
    if not callable(can_set_input):
        return _reject("input_capability_unavailable", before=before, field="canSetInput")
    try:
        input_allowed = can_set_input(input_index, source)
    except Exception as exc:
        return _reject("input_capability_unavailable", before=before, field="canSetInput", **_exception_details(exc))
    if type(input_allowed) is not bool:
        return _reject(
            "input_capability_unavailable",
            before=before,
            field="canSetInput",
            observed_type=type(input_allowed).__name__,
        )
    if not input_allowed:
        return _reject(
            "input_connection_not_allowed",
            before=before,
            destination_path=destination_path,
            input_index=input_index,
            source_path=source_path,
        )

    mutation_error = None
    try:
        set_input_result = destination.setInput(input_index, source)
        if set_input_result is not True:
            code = "set_input_returned_false" if set_input_result is False else "invalid_set_input_result"
            mutation_error = _error(
                "mutation",
                code,
                return_type=type(set_input_result).__name__,
            )
    except Exception as exc:
        mutation_error = _error("mutation", "set_input_failed", **_exception_details(exc))

    readback = None
    current_destination = None
    actual_source = None
    current_actual_source = None
    verification_errors = []
    try:
        readback, current_destination, actual_source, current_actual_source = probe_input_exact(
            nuke, destination_path, input_index
        )
    except ObservationError as exc:
        verification_errors.append({"probe": "readback", **_observation_details(exc)})
    except Exception as exc:
        verification_errors.append({"probe": "readback", **_exception_details(exc)})

    after = None
    try:
        after = scene_digest(nuke)
    except ObservationError as exc:
        verification_errors.append({"probe": "scene_digest", **_observation_details(exc)})
    except Exception as exc:
        verification_errors.append({"probe": "scene_digest", **_exception_details(exc)})

    effect = "ambiguous"
    if readback is not None:
        observed_source = readback["source"]
        observed_path = observed_source["full_name"] if observed_source is not None else None
        logical_match = observed_path == source_path
        effect = "verified" if logical_match else "mismatch"
        destination_matches = _same_node_handle(destination, current_destination)
        source_matches = (
            actual_source is None and current_actual_source is None and source is None
            if source_path is None
            else actual_source is not None
            and current_actual_source is not None
            and source is not None
            and _same_node_handle(source, actual_source)
            and _same_node_handle(source, current_actual_source)
            and _same_node_handle(actual_source, current_actual_source)
        )
        if not destination_matches or not source_matches:
            verification_errors.append(
                {
                    "probe": "readback",
                    "code": "handle_identity_drift",
                    "message": "connection handles do not match the current exact graph",
                    "destination_matches": destination_matches,
                    "source_matches": source_matches,
                }
            )
            if logical_match:
                effect = "ambiguous"
        if logical_match and any(item["probe"] == "scene_digest" for item in verification_errors):
            effect = "ambiguous"

    error = _combine_mutation_and_verification_errors(mutation_error, verification_errors)
    return _result(
        execution_status="failed" if error is not None else "completed",
        effect_verification=effect,
        before_scene_digest=before,
        after_scene_digest=after,
        readback=readback,
        mutation_may_have_completed=True,
        retry_safe=False,
        error=error,
    )


def _combine_mutation_and_verification_errors(
    mutation_error: Optional[dict[str, Any]], verification_errors: list[dict[str, Any]]
) -> Optional[dict[str, Any]]:
    error = mutation_error
    if error is not None and verification_errors:
        error["details"]["verification_errors"] = verification_errors
    elif error is None and verification_errors:
        identity_drift = any(item.get("code") == "handle_identity_drift" for item in verification_errors)
        node_still_present = any(item.get("code") == "node_still_present" for item in verification_errors)
        failed_probes = {item["probe"] for item in verification_errors}
        if identity_drift:
            code = "handle_identity_drift"
        elif node_still_present:
            code = "node_still_present"
        elif failed_probes == {"readback"}:
            code = "readback_unavailable"
        elif failed_probes == {"scene_digest"}:
            code = "after_scene_digest_unavailable"
        else:
            code = "verification_failed"
        error = _error("verification", code, errors=verification_errors)
    return error
