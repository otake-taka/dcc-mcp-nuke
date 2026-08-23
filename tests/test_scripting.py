from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from dcc_mcp_nuke import scripting

ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = ROOT / "src" / "dcc_mcp_nuke" / "skills" / "nuke-scripting"
HANDLER_PATH = SKILL_ROOT / "scripts" / "execute_python.py"


@pytest.fixture(autouse=True)
def _reset_scripting(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setitem(sys.modules, "nuke", SimpleNamespace(marker="fake-nuke"))
    scripting.configure_scripting_for_process(enabled=False, approved_roots=[tmp_path])
    yield
    scripting.configure_scripting_for_process(enabled=False, approved_roots=[])


def _enable(root: Path) -> None:
    scripting.configure_scripting_for_process(enabled=True, approved_roots=[root])


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_script(path: Path, source: str) -> str:
    path.write_text(source, encoding="utf-8")
    return _sha256(source)


def test_default_kill_switch_rejects_before_source_validation(tmp_path: Path):
    missing = tmp_path / "missing.py"

    response = scripting.execute_python(
        purpose="prove disabled execution is fail-closed",
        file_path=str(missing),
        sha256="0" * 64,
    )

    assert response["execution_status"] == "rejected"
    assert response["error"]["code"] == "scripting_disabled"
    assert str(missing) not in json.dumps(response)


def test_explicit_process_local_enable_executes_inline_on_main_thread(tmp_path: Path):
    _enable(tmp_path)

    response = scripting.execute_python(
        purpose="prove trusted inline execution",
        code="result = {'thread': __import__('threading').current_thread().name, 'nuke': nuke.marker}",
    )

    assert threading.current_thread() is threading.main_thread()
    assert response["execution_status"] == "completed"
    assert response["effect_verification"] == "unverified"
    assert response["result"] == {
        "value": {"thread": threading.main_thread().name, "nuke": "fake-nuke"},
        "truncated": False,
    }


def test_inline_and_file_execution_have_response_parity(tmp_path: Path):
    _enable(tmp_path)
    source = "print('hello'); result = {'answer': 42}"
    script = tmp_path / "script.py"
    digest = _write_script(script, source)

    inline = scripting.execute_python(purpose="inline parity", code=source)
    file_backed = scripting.execute_python(
        purpose="file parity",
        file_path=str(script),
        sha256=digest,
    )

    assert inline["script_sha256"] == file_backed["script_sha256"] == digest
    assert inline["source_kind"] == "inline"
    assert file_backed["source_kind"] == "file"
    for key in ("execution_status", "effect_verification", "stdout", "stderr", "result"):
        assert inline[key] == file_backed[key]


@pytest.mark.parametrize(
    ("case", "expected_code"),
    [
        ("outside", "source_outside_approved_root"),
        ("missing", "source_not_found"),
        ("wrong_hash", "source_hash_mismatch"),
        ("symlink_escape", "source_outside_approved_root"),
    ],
)
def test_file_source_validation_rejects_unsafe_or_stale_input(
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    case: str,
    expected_code: str,
):
    approved = tmp_path / "approved"
    approved.mkdir()
    outside = tmp_path_factory.mktemp("outside") / "outside.py"
    digest = _write_script(outside, "result = 1")
    _enable(approved)

    if case == "outside":
        candidate, supplied_hash = outside, digest
    elif case == "missing":
        candidate, supplied_hash = approved / "missing.py", "0" * 64
    elif case == "wrong_hash":
        candidate = approved / "script.py"
        _write_script(candidate, "result = 1")
        supplied_hash = "f" * 64
    else:
        candidate = approved / "escape.py"
        candidate.symlink_to(outside)
        supplied_hash = digest

    response = scripting.execute_python(
        purpose=f"reject {case}",
        file_path=str(candidate),
        sha256=supplied_hash,
    )

    assert response["execution_status"] == "rejected"
    assert response["error"]["code"] == expected_code


def test_file_read_failure_is_a_visible_source_rejection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _enable(tmp_path)
    script = tmp_path / "unreadable.py"
    digest = _write_script(script, "result = 1")
    monkeypatch.setattr(scripting.os, "read", lambda _fd, _size: (_ for _ in ()).throw(PermissionError("denied")))

    response = scripting.execute_python(
        purpose="visible source read failure",
        file_path=str(script),
        sha256=digest,
    )

    assert response["execution_status"] == "rejected"
    assert response["error"]["code"] == "source_read_failed"


def test_verification_file_read_failure_is_ambiguous(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _enable(tmp_path)
    probe = tmp_path / "unreadable_probe.py"
    digest = _write_script(probe, "result = 1")
    monkeypatch.setattr(scripting.os, "read", lambda _fd, _size: (_ for _ in ()).throw(PermissionError("denied")))

    response = scripting.execute_python(
        purpose="visible verification read failure",
        code="result = 'executed'",
        verification={"file_path": str(probe), "sha256": digest, "expected": 1},
    )

    assert response["execution_status"] == "completed"
    assert response["effect_verification"] == "ambiguous"
    assert response["verification_error"]["code"] == "source_read_failed"


def test_file_swap_to_outside_symlink_after_open_is_rejected_without_executing_swapped_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    approved = tmp_path / "approved"
    approved.mkdir()
    script = approved / "race.py"
    safe_source = "result = 'approved'"
    digest = _write_script(script, safe_source)
    outside = tmp_path / "outside.py"
    _write_script(outside, "nuke.outside_executed = True; result = 'outside'")
    _enable(approved)
    real_open = os.open

    def open_then_swap(path, flags, mode=0o777, *, dir_fd=None):
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        Path(path).unlink()
        Path(path).symlink_to(outside)
        return fd

    monkeypatch.setattr(scripting.os, "open", open_then_swap)

    response = scripting.execute_python(
        purpose="reject file identity race",
        file_path=str(script),
        sha256=digest,
    )

    assert response["execution_status"] == "rejected"
    assert response["error"]["code"] == "source_identity_changed"
    assert not hasattr(sys.modules["nuke"], "outside_executed")


def test_source_text_is_not_echoed_in_success_or_error(tmp_path: Path):
    _enable(tmp_path)
    secret_source = "raise RuntimeError('source_marker_that_must_not_echo')"

    response = scripting.execute_python(purpose="redaction probe", code=secret_source)

    encoded = json.dumps(response)
    assert secret_source not in encoded
    assert "source_marker_that_must_not_echo" not in encoded
    assert response["error"]["type"] == "RuntimeError"


def test_compile_failure_is_structured_and_effect_unverified(tmp_path: Path):
    _enable(tmp_path)

    response = scripting.execute_python(purpose="structured failure", code="result =")

    assert response["execution_status"] == "failed"
    assert response["effect_verification"] == "unverified"
    assert response["error"]["phase"] == "compile"
    assert response["error"]["type"] == "SyntaxError"


@pytest.mark.parametrize(
    ("source", "error_type"), [("raise ValueError('bad')", "ValueError"), ("raise SystemExit(9)", "SystemExit")]
)
def test_runtime_failure_without_probe_is_ambiguous(tmp_path: Path, source: str, error_type: str):
    _enable(tmp_path)

    response = scripting.execute_python(purpose="structured runtime failure", code=source)

    assert response["execution_status"] == "failed"
    assert response["effect_verification"] == "ambiguous"
    assert response["error"]["phase"] == "runtime"
    assert response["error"]["type"] == error_type


@pytest.mark.parametrize(
    ("probe", "expected", "state"),
    [
        ("result = nuke.effect", 4, "verified"),
        ("result = nuke.effect", 5, "mismatch"),
        ("raise LookupError()", 4, "ambiguous"),
    ],
)
def test_runtime_failure_still_runs_supplied_effect_probe(
    tmp_path: Path,
    probe: str,
    expected: object,
    state: str,
):
    _enable(tmp_path)

    response = scripting.execute_python(
        purpose="verify partial runtime effect",
        code="nuke.effect = 4; raise RuntimeError('after effect')",
        verification={"code": probe, "expected": expected},
    )

    assert response["execution_status"] == "failed"
    assert response["error"]["type"] == "RuntimeError"
    assert response["effect_verification"] == state


def test_stdout_stderr_and_large_result_are_bounded(tmp_path: Path):
    _enable(tmp_path)
    source = "import sys\nprint('o' * 50000)\nprint('e' * 50000, file=sys.stderr)\nresult = 'r' * 100000\n"

    response = scripting.execute_python(purpose="bounded output", code=source)

    assert response["execution_status"] == "completed"
    assert response["stdout"]["truncated"] is True
    assert response["stderr"]["truncated"] is True
    assert len(response["stdout"]["text"]) <= scripting.MAX_OUTPUT_CHARS
    assert len(response["stderr"]["text"]) <= scripting.MAX_OUTPUT_CHARS
    assert response["result"] == {"value": None, "type": "str", "truncated": True}


def test_unserializable_result_returns_type_metadata_without_repr(tmp_path: Path):
    _enable(tmp_path)

    response = scripting.execute_python(purpose="unserializable result", code="result = object()")

    assert response["execution_status"] == "completed"
    assert response["result"] == {
        "value": None,
        "type": "object",
        "truncated": False,
        "unserializable": True,
    }
    assert "object at 0x" not in json.dumps(response)


@pytest.mark.parametrize(
    ("probe", "expected", "state"),
    [
        ("result = 4", 4, "verified"),
        ("result = 5", 4, "mismatch"),
        ("raise LookupError('probe failed')", 4, "ambiguous"),
    ],
)
def test_verification_states(tmp_path: Path, probe: str, expected: object, state: str):
    _enable(tmp_path)

    response = scripting.execute_python(
        purpose="effect verification",
        code="result = 'executed'",
        verification={"code": probe, "expected": expected},
    )

    assert response["execution_status"] == "completed"
    assert response["effect_verification"] == state
    if state == "ambiguous":
        assert response["verification_error"]["phase"] == "verification_runtime"


@pytest.mark.parametrize(
    ("observed_source", "expected"),
    [
        ("result = True", 1),
        ("result = False", 0),
        ("result = {'items': [True, {'value': False}]}", {"items": [1, {"value": 0}]}),
        ("result = 1", 1.0),
        ("result = -0.0", 0.0),
    ],
)
def test_verification_uses_type_sensitive_canonical_json_equality(
    tmp_path: Path,
    observed_source: str,
    expected: object,
):
    _enable(tmp_path)

    response = scripting.execute_python(
        purpose="type-sensitive effect verification",
        code="result = 'executed'",
        verification={"code": observed_source, "expected": expected},
    )

    assert response["execution_status"] == "completed"
    assert response["effect_verification"] == "mismatch"


def test_verification_canonical_json_equality_ignores_object_key_order(tmp_path: Path):
    _enable(tmp_path)

    response = scripting.execute_python(
        purpose="key-order-independent effect verification",
        code="result = 'executed'",
        verification={
            "code": "result = {'outer': {'b': 2, 'a': 1}, 'enabled': True}",
            "expected": {"enabled": True, "outer": {"a": 1, "b": 2}},
        },
    )

    assert response["execution_status"] == "completed"
    assert response["effect_verification"] == "verified"


def test_file_verification_is_rehashed_and_compared(tmp_path: Path):
    _enable(tmp_path)
    probe = tmp_path / "probe.py"
    digest = _write_script(probe, "result = {'node_count': 2}")

    response = scripting.execute_python(
        purpose="file effect verification",
        code="result = 'executed'",
        verification={
            "file_path": str(probe),
            "sha256": digest,
            "expected": {"node_count": 2},
        },
    )

    assert response["effect_verification"] == "verified"
    assert response["verification"]["source_kind"] == "file"
    assert response["verification"]["script_sha256"] == digest


def test_tool_contract_is_strict_sync_main_thread_and_explicitly_dangerous():
    declaration = yaml.safe_load((SKILL_ROOT / "tools.yaml").read_text(encoding="utf-8"))["tools"][0]
    schema = declaration["input_schema"]

    assert declaration["name"] == "execute_python"
    assert declaration["execution"] == "sync"
    assert declaration["affinity"] == "main"
    assert declaration["read_only"] is False
    assert declaration["destructive"] is True
    assert declaration["idempotent"] is False
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["purpose"]
    assert len(schema["oneOf"]) == 2
    assert schema["properties"]["sha256"]["pattern"] == "^[0-9a-fA-F]{64}$"

    skill_doc = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "not a sandbox" in skill_doc
    assert "actual Nuke process authority" in skill_doc
    assert "blind replay" in skill_doc
    assert "DCC_MCP_NUKE_SCRIPTING_ENABLED=true" in skill_doc
    assert "DCC_MCP_SCRIPT_MATERIALIZATION_ROOT" in skill_doc
    assert "single opened file descriptor" in skill_doc
    assert "runtime failure without a probe is `failed` + `ambiguous`" in skill_doc
    assert "completed call without a probe" in skill_doc
    assert "qualified only behind C1.2b and C1.3" in skill_doc


def test_handler_preserves_skill_envelope_and_does_not_trust_meta(tmp_path: Path):
    _enable(tmp_path)
    spec = importlib.util.spec_from_file_location("nuke_scripting_handler", HANDLER_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    response = module.main(
        purpose="handler envelope",
        code="result = 7",
        request_id="caller-controlled",
        instance_id="caller-controlled",
    )

    assert response["success"] is True
    assert response["error"] is None
    assert response["context"]["execution_status"] == "completed"
    encoded = json.dumps(response)
    assert "caller-controlled" not in encoded


@pytest.mark.parametrize(
    ("probe", "expected", "effect"), [("result = 2", 1, "mismatch"), ("raise LookupError()", 1, "ambiguous")]
)
def test_handler_exposes_supplied_postcondition_failure_as_skill_error(
    tmp_path: Path,
    probe: str,
    expected: object,
    effect: str,
):
    _enable(tmp_path)
    spec = importlib.util.spec_from_file_location("nuke_scripting_handler_effect", HANDLER_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    response = module.main(
        purpose="handler postcondition",
        code="result = 'executed'",
        verification={"code": probe, "expected": expected},
    )

    assert response["success"] is False
    assert response["context"]["execution_status"] == "completed"
    assert response["context"]["effect_verification"] == effect
    assert response["message"] != "Executed trusted Python in Nuke"


def test_handler_treats_completed_without_probe_as_visible_unverified_success(tmp_path: Path):
    _enable(tmp_path)
    spec = importlib.util.spec_from_file_location("nuke_scripting_handler_unverified", HANDLER_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    response = module.main(purpose="handler unverified", code="result = 1")

    assert response["success"] is True
    assert response["context"]["execution_status"] == "completed"
    assert response["context"]["effect_verification"] == "unverified"
    assert "unverified" in response["message"].lower()
