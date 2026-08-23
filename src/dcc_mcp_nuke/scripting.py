"""Trusted, process-local Python execution mechanics for Nuke.

This module is deliberately not a sandbox. Enabled calls execute with the
authority of the actual Nuke process. Authentication, exact-instance leases,
request correlation, transport timeout truth, and replay control belong to
dcc-mcp-core and are not inferred from caller-supplied arguments here.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

MAX_OUTPUT_CHARS = 16_384
MAX_RESULT_BYTES = 32_768
MAX_SOURCE_BYTES = 1_048_576

_scripting_enabled = False
_approved_roots: tuple[Path, ...] = ()


class SourceValidationError(ValueError):
    """A source failed the provider-owned path or digest contract."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class _BoundedText:
    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._parts: list[str] = []
        self._length = 0
        self.truncated = False

    def write(self, value: str) -> int:
        text = str(value)
        remaining = max(0, self._limit - self._length)
        if remaining:
            kept = text[:remaining]
            self._parts.append(kept)
            self._length += len(kept)
        if len(text) > remaining:
            self.truncated = True
        return len(text)

    def flush(self) -> None:
        return None

    def as_dict(self) -> dict[str, Any]:
        return {"text": "".join(self._parts), "truncated": self.truncated}


def configure_scripting_for_process(*, enabled: bool, approved_roots: Sequence[str | Path]) -> None:
    """Set the explicit process-local provider gate and file roots.

    This is an embedding/test hook, not a tool-call argument. The disabled
    default is restored on every fresh interpreter process.
    """
    global _approved_roots, _scripting_enabled
    _scripting_enabled = bool(enabled)
    _approved_roots = tuple(Path(root).expanduser() for root in approved_roots)


def _effective_roots() -> tuple[Path, ...]:
    if _approved_roots:
        return _approved_roots
    try:
        from dcc_mcp_core.script_materialization import default_script_materialization_root

        return (default_script_materialization_root(),)
    except ImportError:
        return ()


def _digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _load_file_source(file_path: str, expected_sha256: str) -> tuple[str, str, str]:
    candidate = Path(file_path).expanduser()
    if not candidate.is_absolute():
        raise SourceValidationError("source_path_not_absolute", "file_path must be absolute")
    if candidate.suffix.lower() != ".py":
        raise SourceValidationError("source_not_python", "file_path must end in .py")
    if not candidate.exists():
        raise SourceValidationError("source_not_found", "script file does not exist")
    if not candidate.is_file():
        raise SourceValidationError("source_not_regular_file", "script path is not a regular file")

    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise SourceValidationError("source_not_found", "script file does not exist") from exc
    except OSError as exc:
        raise SourceValidationError("source_resolve_failed", "script path could not be resolved") from exc
    approved = False
    for root in _effective_roots():
        try:
            resolved.relative_to(root.resolve(strict=False))
            approved = True
            break
        except ValueError:
            continue
    if not approved:
        raise SourceValidationError(
            "source_outside_approved_root",
            "script file resolves outside provider-approved roots",
        )

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(resolved), flags)
    except FileNotFoundError as exc:
        raise SourceValidationError("source_not_found", "script file does not exist") from exc
    except OSError as exc:
        raise SourceValidationError(
            "source_open_failed", "script source could not be opened without following links"
        ) from exc

    try:
        opened_stat = os.fstat(fd)
        if not stat.S_ISREG(opened_stat.st_mode):
            raise SourceValidationError("source_not_regular_file", "opened script source is not a regular file")
        try:
            current_stat = os.stat(str(resolved), follow_symlinks=False)
        except OSError as exc:
            raise SourceValidationError(
                "source_identity_changed",
                "script path identity changed while it was being opened",
            ) from exc
        if not stat.S_ISREG(current_stat.st_mode) or not os.path.samestat(opened_stat, current_stat):
            raise SourceValidationError(
                "source_identity_changed",
                "script path identity changed while it was being opened",
            )

        chunks = []
        total = 0
        while True:
            try:
                chunk = os.read(fd, min(65_536, MAX_SOURCE_BYTES + 1 - total))
            except OSError as exc:
                raise SourceValidationError("source_read_failed", "script source could not be read") from exc
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_SOURCE_BYTES:
                raise SourceValidationError("source_too_large", "script source exceeds the provider limit")
        body = b"".join(chunks)
    finally:
        os.close(fd)
    actual_sha256 = _digest(body)
    if actual_sha256.lower() != expected_sha256.lower():
        raise SourceValidationError("source_hash_mismatch", "script sha256 does not match the bytes read")
    try:
        source = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SourceValidationError("source_not_utf8", "script source must be UTF-8") from exc
    return source, actual_sha256, str(resolved)


def _load_source(
    *,
    code: str | None,
    file_path: str | None,
    sha256: str | None,
) -> tuple[str, str, str, str]:
    if code is not None and file_path is None and sha256 is None:
        body = code.encode("utf-8")
        if len(body) > MAX_SOURCE_BYTES:
            raise SourceValidationError("source_too_large", "inline source exceeds the provider limit")
        digest = _digest(body)
        return code, digest, "inline", f"<nuke-script:{digest[:12]}>"
    if code is None and file_path is not None and sha256 is not None:
        source, digest, resolved = _load_file_source(file_path, sha256)
        return source, digest, "file", resolved
    raise SourceValidationError(
        "invalid_source_contract",
        "provide exactly inline code or absolute file_path with sha256",
    )


def _redact_message(message: str, sources: Iterable[str]) -> str:
    redacted = message[:1_024]
    for source in sources:
        if redacted and redacted in source:
            redacted = "<source-derived-message-redacted>"
        if source:
            redacted = redacted.replace(source, "<source-redacted>")
        for line in source.splitlines():
            token = line.strip()
            if len(token) >= 8:
                redacted = redacted.replace(token, "<source-line-redacted>")
    return redacted


def _structured_exception(exc: BaseException, *, phase: str, sources: Iterable[str]) -> dict[str, Any]:
    error = {
        "phase": phase,
        "type": type(exc).__name__,
        "message": _redact_message(str(exc), sources),
    }
    if isinstance(exc, SyntaxError):
        if exc.lineno is not None:
            error["line"] = exc.lineno
        if exc.offset is not None:
            error["offset"] = exc.offset
    return error


def _bounded_result(value: Any) -> dict[str, Any]:
    value_type = type(value).__name__
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        normalized = json.loads(encoded)
    except (TypeError, ValueError, OverflowError):
        return {
            "value": None,
            "type": value_type,
            "truncated": False,
            "unserializable": True,
        }
    if len(encoded.encode("utf-8")) > MAX_RESULT_BYTES:
        return {"value": None, "type": value_type, "truncated": True}
    return {"value": normalized, "truncated": False}


def _canonical_json_equal(left: Any, right: Any) -> bool:
    """Compare normalized JSON values by their type-sensitive canonical bytes."""

    def encode(value: Any) -> bytes:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")

    return encode(left) == encode(right)


def _run_source(source: str, filename: str, *, phase_prefix: str = "") -> dict[str, Any]:
    stdout = _BoundedText(MAX_OUTPUT_CHARS)
    stderr = _BoundedText(MAX_OUTPUT_CHARS)
    compile_phase = f"{phase_prefix}compile"
    runtime_phase = f"{phase_prefix}runtime"
    try:
        compiled = compile(source, filename, "exec")
    except BaseException as exc:
        return {
            "error": _structured_exception(exc, phase=compile_phase, sources=[source]),
            "stdout": stdout.as_dict(),
            "stderr": stderr.as_dict(),
        }

    try:
        import nuke

        globals_ = {"__name__": "__dcc_mcp_nuke_script__", "nuke": nuke, "result": None}
        with redirect_stdout(stdout), redirect_stderr(stderr):
            exec(compiled, globals_)
        return {
            "result": _bounded_result(globals_.get("result")),
            "stdout": stdout.as_dict(),
            "stderr": stderr.as_dict(),
        }
    except BaseException as exc:
        return {
            "error": _structured_exception(exc, phase=runtime_phase, sources=[source]),
            "stdout": stdout.as_dict(),
            "stderr": stderr.as_dict(),
        }


def execute_python(
    *,
    purpose: str,
    code: str | None = None,
    file_path: str | None = None,
    sha256: str | None = None,
    verification: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute trusted arbitrary Python after provider-owned validation."""
    started = time.monotonic()
    if not _scripting_enabled:
        return {
            "execution_status": "rejected",
            "effect_verification": "unverified",
            "error": {
                "code": "scripting_disabled",
                "phase": "predispatch",
                "type": "ScriptingDisabled",
                "message": "trusted Nuke scripting is disabled for this process",
            },
            "duration_ms": round((time.monotonic() - started) * 1_000, 3),
        }
    if not isinstance(purpose, str) or not purpose.strip():
        return {
            "execution_status": "rejected",
            "effect_verification": "unverified",
            "error": {
                "code": "invalid_purpose",
                "phase": "source_validation",
                "type": "SourceValidationError",
                "message": "purpose must be a non-empty string",
            },
            "duration_ms": round((time.monotonic() - started) * 1_000, 3),
        }

    try:
        source, script_sha256, source_kind, filename = _load_source(
            code=code,
            file_path=file_path,
            sha256=sha256,
        )
    except SourceValidationError as exc:
        return {
            "execution_status": "rejected",
            "effect_verification": "unverified",
            "error": {
                "code": exc.code,
                "phase": "source_validation",
                "type": type(exc).__name__,
                "message": str(exc),
            },
            "duration_ms": round((time.monotonic() - started) * 1_000, 3),
        }

    response: dict[str, Any] = {
        "script_sha256": script_sha256,
        "source_kind": source_kind,
        "execution_status": "completed",
        "effect_verification": "unverified",
    }
    execution = _run_source(source, filename)
    response.update({key: execution[key] for key in ("stdout", "stderr")})
    if "error" in execution:
        response["execution_status"] = "failed"
        response["error"] = execution["error"]
        if execution["error"]["phase"] == "compile":
            response["duration_ms"] = round((time.monotonic() - started) * 1_000, 3)
            return response
        response["effect_verification"] = "ambiguous"
    else:
        response["result"] = execution["result"]

    if verification is not None:
        try:
            probe_source, probe_sha256, probe_kind, probe_filename = _load_source(
                code=verification.get("code"),
                file_path=verification.get("file_path"),
                sha256=verification.get("sha256"),
            )
        except SourceValidationError as exc:
            response["effect_verification"] = "ambiguous"
            response["verification_error"] = {
                "code": exc.code,
                "phase": "verification_source",
                "type": type(exc).__name__,
                "message": str(exc),
            }
        else:
            probe = _run_source(probe_source, probe_filename, phase_prefix="verification_")
            response["verification"] = {
                "source_kind": probe_kind,
                "script_sha256": probe_sha256,
            }
            if "error" in probe:
                response["effect_verification"] = "ambiguous"
                response["verification_error"] = probe["error"]
            else:
                observed = probe["result"]
                expected = _bounded_result(verification.get("expected"))
                response["verification"]["observed"] = observed
                response["verification"]["expected"] = expected
                if observed.get("unserializable") or observed.get("truncated"):
                    response["effect_verification"] = "ambiguous"
                elif expected.get("unserializable") or expected.get("truncated"):
                    response["effect_verification"] = "ambiguous"
                elif _canonical_json_equal(observed["value"], expected["value"]):
                    response["effect_verification"] = "verified"
                else:
                    response["effect_verification"] = "mismatch"

    response["duration_ms"] = round((time.monotonic() - started) * 1_000, 3)
    return response


__all__ = [
    "MAX_OUTPUT_CHARS",
    "MAX_RESULT_BYTES",
    "MAX_SOURCE_BYTES",
    "configure_scripting_for_process",
    "execute_python",
]
