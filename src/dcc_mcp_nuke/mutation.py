"""Typed, preconditioned Nuke graph mutations."""

from __future__ import annotations

import math
import string
from typing import Any, Mapping, Optional

from dcc_mcp_nuke.observation import ObservationError, get_knob_exact, resolve_exact_knob, scene_digest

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
