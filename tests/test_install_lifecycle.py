from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
import threading
import types
import urllib.error
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml


def test_install_defaults_to_a_non_mutating_agent_plan(tmp_path: Path) -> None:
    host_dir = tmp_path / "Nuke16.0v9"
    host_dir.mkdir()
    (host_dir / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}").mkdir(parents=True)
    host = host_dir / ("Nuke16.0.exe" if os.name == "nt" else "Nuke16.0")
    host.write_text("synthetic host", encoding="utf-8")

    profile = tmp_path / "profile"
    env = os.environ.copy()
    env.update({"HOME": str(profile), "USERPROFILE": str(profile)})

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "dcc_mcp_nuke.install_cli",
            "install",
            "--json",
            "--dcc-path",
            str(host),
            "--python",
            sys.executable,
        ],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["schema_version"] == 1
    assert result["status"] == "planned"
    assert result["dcc_type"] == "nuke"
    assert result["plan"]["host_version"] == "16.0v9"
    assert Path(result["plan"]["python"]["executable"]) == Path(sys.executable).absolute()
    assert result["next_steps"] == [
        {
            "id": "execute",
            "description": "Execute the validated Nuke install plan.",
            "command": [
                "dcc-mcp-nuke",
                "install",
                "--json",
                "--yes",
                "--dcc-path",
                str(host.resolve()),
                "--python",
                str(Path(sys.executable).absolute()),
            ],
            "why": "Planning does not modify Nuke or the install receipt.",
        }
    ]
    assert not profile.exists()


def test_install_receipt_round_trip_preserves_shared_profile_init(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host_dir = tmp_path / "Nuke16.0v9"
    host_dir.mkdir()
    host = host_dir / ("Nuke16.0.exe" if os.name == "nt" else "Nuke16.0")
    host.write_text("synthetic host", encoding="utf-8")
    profile = tmp_path / "profile"
    profile.mkdir()
    shared_init = profile / "init.py"
    shared_init.write_text("# user-owned Nuke startup\n", encoding="utf-8")
    monkeypatch.setenv("DCC_MCP_NUKE_PROFILE", str(profile))
    monkeypatch.setenv("DCC_MCP_REGISTRY_DIR", str(tmp_path / "registry"))
    monkeypatch.setenv("DCC_MCP_INSTALL_VERIFY_TIMEOUT", "0.01")

    (host_dir / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}").mkdir(parents=True)

    from dcc_mcp_nuke import install_cli

    common = ["--json", "--dcc-path", str(host), "--python", sys.executable]

    assert install_cli.main(["install", *common, "--yes"]) == 40
    installed = json.loads(capsys.readouterr().out)
    assert installed["status"] == "partial"
    assert installed["verify"]["failure_stage"] == "readiness"
    receipt_path = Path(installed["receipt_path"])
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    owned = {Path(item["path"]) for item in receipt["files"]}
    assert owned == {
        profile / "dcc-mcp-nuke" / "init.py",
        profile / "dcc-mcp-nuke" / "menu.py",
    }
    assert all(path.is_file() for path in owned)
    assert all(len(item["sha256"]) == 64 for item in receipt["files"])
    assert "# user-owned Nuke startup" in shared_init.read_text(encoding="utf-8")
    assert "DCC-MCP NUKE MANAGED START" in shared_init.read_text(encoding="utf-8")

    assert install_cli.main(["uninstall", *common]) == 0
    capsys.readouterr()
    assert receipt_path.is_file()

    assert install_cli.main(["uninstall", *common, "--yes"]) == 0
    removed = json.loads(capsys.readouterr().out)
    assert removed["status"] == "ok"
    assert not receipt_path.exists()
    assert all(not path.exists() for path in owned)
    assert shared_init.read_text(encoding="utf-8") == "# user-owned Nuke startup\n"

    assert install_cli.main(["uninstall", *common, "--yes"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ok"


def test_packaged_nuke_startup_captures_import_and_startup_errors() -> None:
    startup = (Path(__file__).resolve().parents[1] / "src" / "dcc_mcp_nuke" / "nuke_plugin" / "init.py").read_text(
        encoding="utf-8"
    )

    assert "capture_bootstrap_errors" in startup
    assert 'phase="import"' in startup
    assert 'phase="startup"' in startup


def test_distribution_exposes_the_standard_lifecycle_entry_point() -> None:
    pyproject = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")

    assert "[project.scripts]" in pyproject
    assert 'dcc-mcp-nuke = "dcc_mcp_nuke.install_cli:main"' in pyproject
    assert "dcc-mcp-core>=0.20.8,<1.0.0" in pyproject


def test_diagnostics_ping_is_typed_read_only_and_reports_host_readiness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    skill = Path(__file__).resolve().parents[1] / "src" / "dcc_mcp_nuke" / "skills" / "nuke-diagnostics"
    tools = yaml.safe_load((skill / "tools.yaml").read_text(encoding="utf-8"))["tools"]
    ping = next(tool for tool in tools if tool["name"] == "ping")
    assert ping["read_only"] is True
    assert ping["affinity"] == "main"

    monkeypatch.setitem(
        sys.modules,
        "nuke",
        types.SimpleNamespace(env={"gui": True, "NukeVersionString": "16.0v9"}),
    )
    namespace = runpy.run_path(str(skill / "scripts" / "ping.py"))

    assert namespace["main"]() == {
        "ready": True,
        "dcc": "nuke",
        "host_version": "16.0v9",
        "gui": True,
    }


def test_install_runbook_covers_lifecycle_platforms_and_nuke_preflight() -> None:
    runbook = (Path(__file__).resolve().parents[1] / "install.md").read_text(encoding="utf-8")

    for heading in (
        "## Requirements",
        "## Supported versions",
        "## Agent quick path",
        "## Manual path",
        "## Verify",
        "## Upgrade",
        "## Uninstall",
        "## Troubleshooting",
    ):
        assert heading in runbook
    for platform_name in ("Windows", "macOS", "Linux"):
        assert platform_name in runbook
    for verb in ("install", "status", "verify", "upgrade", "uninstall"):
        assert f"dcc-mcp-nuke {verb}" in runbook
    assert "NUKE_PATH" in runbook
    assert "never used as the writable\nprofile" in runbook
    assert "Nuke 14" in runbook and "Python 3.9" in runbook
    assert "Nuke 16" in runbook and "Python 3.11" in runbook
    assert "bootstrap" in runbook.lower()


def test_ci_runs_the_install_lifecycle_smoke_explicitly() -> None:
    workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert "Install lifecycle smoke" in workflow
    assert "python -m pytest tests/test_install_lifecycle.py" in workflow


def test_ci_covers_supported_nuke_embedded_python_lines() -> None:
    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    versions = set(workflow["jobs"]["test"]["strategy"]["matrix"]["python"])
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")

    assert {"3.9", "3.10", "3.11", "3.13"} <= versions
    assert 'Programming Language :: Python :: 3.13"' in pyproject


def test_status_detects_and_install_repairs_a_receipted_missing_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host_dir = tmp_path / "Nuke16.0v9"
    (host_dir / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}").mkdir(parents=True)
    host = host_dir / ("Nuke16.0.exe" if os.name == "nt" else "Nuke16.0")
    host.write_text("synthetic host", encoding="utf-8")
    profile = tmp_path / "profile"
    monkeypatch.setenv("DCC_MCP_NUKE_PROFILE", str(profile))
    monkeypatch.setenv("DCC_MCP_REGISTRY_DIR", str(tmp_path / "registry"))
    common = ["--json", "--dcc-path", str(host), "--python", sys.executable]

    from dcc_mcp_nuke.install_cli import main

    assert main(["install", *common, "--yes"]) == 40
    installed = json.loads(capsys.readouterr().out)
    receipt = json.loads(Path(installed["receipt_path"]).read_text(encoding="utf-8"))
    Path(receipt["files"][0]["path"]).unlink()

    assert main(["status", *common]) == 10
    status = json.loads(capsys.readouterr().out)
    assert status["install_state"] == "repair"

    assert main(["install", *common, "--yes"]) == 40
    capsys.readouterr()
    assert main(["status", *common]) == 0
    repaired = json.loads(capsys.readouterr().out)
    assert repaired["install_state"] == "current"


def test_failed_upgrade_restores_plugin_registration_and_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host_dir = tmp_path / "Nuke16.0v9"
    (host_dir / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}").mkdir(parents=True)
    host = host_dir / ("Nuke16.0.exe" if os.name == "nt" else "Nuke16.0")
    host.write_text("synthetic host", encoding="utf-8")
    profile = tmp_path / "profile"
    profile.mkdir()
    shared_init = profile / "init.py"
    shared_init.write_text("# studio startup\n", encoding="utf-8")
    monkeypatch.setenv("DCC_MCP_NUKE_PROFILE", str(profile))
    monkeypatch.setenv("DCC_MCP_REGISTRY_DIR", str(tmp_path / "registry"))
    common = ["--json", "--dcc-path", str(host), "--python", sys.executable]

    from dcc_mcp_nuke import _installer
    from dcc_mcp_nuke.install_cli import main

    assert main(["install", *common, "--yes"]) == 40
    installed = json.loads(capsys.readouterr().out)
    receipt_path = Path(installed["receipt_path"])
    receipt_before = receipt_path.read_bytes()
    shared_before = shared_init.read_bytes()
    plugin_root = profile / "dcc-mcp-nuke"
    plugin_before = {path.name: path.read_bytes() for path in plugin_root.iterdir()}

    monkeypatch.setattr(
        _installer,
        "_write_json_atomic",
        lambda _path, _payload: (_ for _ in ()).throw(OSError("injected receipt commit failure")),
    )
    assert main(["upgrade", *common, "--yes"]) == 30
    failed = json.loads(capsys.readouterr().out)

    assert failed["verify"]["failure_stage"] == "install"
    assert receipt_path.read_bytes() == receipt_before
    assert shared_init.read_bytes() == shared_before
    assert {path.name: path.read_bytes() for path in plugin_root.iterdir()} == plugin_before
    staging = profile / ".dcc-mcp" / "staging"
    assert not staging.exists() or not any(staging.iterdir())


def test_preflight_rejects_python_that_does_not_match_nukes_embedded_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host_dir = tmp_path / "Nuke16.0v9"
    mismatched_python = "3.11" if sys.version_info[:2] == (3, 10) else "3.10"
    (host_dir / "lib" / f"python{mismatched_python}").mkdir(parents=True)
    host = host_dir / ("Nuke16.0.exe" if os.name == "nt" else "Nuke16.0")
    host.write_text("synthetic host", encoding="utf-8")
    profile = tmp_path / "profile"
    monkeypatch.setenv("DCC_MCP_NUKE_PROFILE", str(profile))

    from dcc_mcp_nuke.install_cli import main

    assert main(["install", "--json", "--dcc-path", str(host), "--python", sys.executable]) == 10
    failed = json.loads(capsys.readouterr().out)
    assert failed["verify"]["failure_stage"] == "python_compatibility"
    assert f"requires Python {mismatched_python}" in failed["verify"]["failure_reason"]
    assert not profile.exists()


def test_install_plan_does_not_treat_nuke_path_as_the_writable_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host_dir = tmp_path / "Nuke16.0v9"
    (host_dir / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}").mkdir(parents=True)
    host = host_dir / ("Nuke16.0.exe" if os.name == "nt" else "Nuke16.0")
    host.write_text("synthetic host", encoding="utf-8")
    user_home = tmp_path / "user-home"
    shared_plugin_path = tmp_path / "studio-shared-nuke-path"
    shared_plugin_path.mkdir()
    sentinel = shared_plugin_path / "studio-init.py"
    sentinel.write_text("do not modify", encoding="utf-8")
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("USERPROFILE", str(user_home))
    monkeypatch.setenv("NUKE_PATH", str(shared_plugin_path))
    monkeypatch.delenv("DCC_MCP_NUKE_PROFILE", raising=False)

    from dcc_mcp_nuke import _installer
    from dcc_mcp_nuke.install_cli import main

    monkeypatch.setattr(
        _installer,
        "_query_python",
        lambda _path: {
            "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.0",
            "python_root": str(tmp_path / "site-packages"),
            "core_version": "0.20.19",
        },
    )

    assert main(["install", "--json", "--dcc-path", str(host), "--python", sys.executable]) == 0
    result = json.loads(capsys.readouterr().out)

    assert result["plan"]["profile_path"] == str(user_home / ".nuke")
    assert result["plan"]["profile_source"] == "default_user_profile"
    assert sentinel.read_text(encoding="utf-8") == "do not modify"
    assert not (shared_plugin_path / "dcc-mcp-nuke").exists()
    assert not user_home.exists()


def test_selected_python_symlink_is_preserved_in_the_install_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    host_dir = tmp_path / "Nuke16.0v9"
    (host_dir / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}").mkdir(parents=True)
    host = host_dir / ("Nuke16.0.exe" if os.name == "nt" else "Nuke16.0")
    host.write_text("synthetic host", encoding="utf-8")
    selected_python = tmp_path / "venv" / ("python.exe" if os.name == "nt" else "python")
    selected_python.parent.mkdir()
    try:
        selected_python.symlink_to(Path(sys.executable))
    except OSError as exc:
        pytest.skip(f"The test platform cannot create interpreter symlinks: {exc}")

    from dcc_mcp_nuke import _installer
    from dcc_mcp_nuke.install_cli import main

    queried: list[Path] = []

    def query_selected_python(path: Path) -> dict[str, str]:
        queried.append(path)
        return {
            "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.0",
            "python_root": str(tmp_path / "site-packages"),
            "core_version": "0.20.19",
        }

    monkeypatch.setattr(_installer, "_query_python", query_selected_python)

    assert _installer._resolve_python(str(selected_python), host, {}) == (selected_python.absolute(), "--python")
    assert main(["install", "--json", "--dcc-path", str(host), "--python", str(selected_python)]) == 0
    result = json.loads(capsys.readouterr().out)

    assert result["plan"]["python"]["executable"] == str(selected_python.absolute())
    assert result["next_steps"][0]["command"][-1] == str(selected_python.absolute())
    assert queried == [selected_python.absolute()]


def test_discovered_python_candidate_preserves_its_symlink_path(tmp_path: Path) -> None:
    from dcc_mcp_nuke._installer import _python_candidates

    host_dir = tmp_path / "Nuke16.0v9"
    host_dir.mkdir()
    host = host_dir / ("Nuke16.0.exe" if os.name == "nt" else "Nuke16.0")
    host.write_text("synthetic host", encoding="utf-8")
    selected_python = host_dir / ("python.exe" if os.name == "nt" else "python")
    try:
        selected_python.symlink_to(Path(sys.executable))
    except OSError as exc:
        pytest.skip(f"The test platform cannot create interpreter symlinks: {exc}")

    assert _python_candidates(host) == (selected_python.absolute(),)


class _ReadinessResponse:
    def __init__(self, body: bytes, content_type: str = "application/json", status: int = 200) -> None:
        self.body = body
        self.headers = {"Content-Type": content_type}
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, limit: int) -> bytes:
        return self.body[:limit]

    def close(self) -> None:
        pass


def _ready_response(request_id: str) -> bytes:
    return json.dumps(
        {
            "request_id": request_id,
            "output": {"ready": True, "dcc": "nuke", "host_version": "16.0v9", "gui": True},
        }
    ).encode("utf-8")


def _set_readiness_opener(monkeypatch: pytest.MonkeyPatch, installer, open_request) -> None:
    monkeypatch.setattr(
        installer.urllib.request,
        "build_opener",
        lambda *_handlers: types.SimpleNamespace(open=open_request),
    )


def test_readiness_probe_rejects_non_loopback_registry_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    from dcc_mcp_nuke import _installer

    monkeypatch.setattr(
        _installer.urllib.request,
        "build_opener",
        lambda *_handlers: (_ for _ in ()).throw(AssertionError("unsafe transport attempted")),
    )

    result = _installer._safe_probe("https://example.com/mcp", 0.1)

    assert result["success"] is False
    assert result["status"] == "probe_unsafe_url"


def test_readiness_probe_posts_one_correlated_rest_call_to_the_mcp_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    from dcc_mcp_nuke import _installer

    requests = []
    request_ids = []

    def open_rest(request, *, timeout):
        requests.append(request)
        assert timeout == 0.5
        assert request.full_url == "http://127.0.0.1:17777/v1/dcc/nuke/call"
        assert request.get_method() == "POST"
        assert request.headers["Content-type"] == "application/json"
        assert request.headers["Accept"] == "application/json"
        request_id = request.headers["X-request-id"]
        assert request_id.strip()
        suffix = request_id.removeprefix("nuke-install-readiness-")
        assert uuid.UUID(suffix).hex == suffix
        request_ids.append(request_id)
        payload = json.loads(request.data)
        assert payload == {"backend_tool": "nuke_diagnostics__ping", "arguments": {}}
        return _ReadinessResponse(_ready_response(request_id))

    _set_readiness_opener(monkeypatch, _installer, open_rest)

    result = _installer._safe_probe("http://127.0.0.1:17777/mcp?ignored=yes", 0.5)

    assert result["success"] is True
    assert result["status"] == "probe_ok"
    assert len(requests) == 1
    assert result["result"]["request_id"] == request_ids[0]


@pytest.mark.parametrize(
    "output",
    [
        {"ready": False, "dcc": "nuke", "host_version": "16.0v9", "gui": True},
        {"dcc": "nuke", "host_version": "16.0v9", "gui": True},
        {"ready": True, "dcc": "maya", "host_version": "16.0v9", "gui": True},
        {"ready": True, "dcc": "nuke", "gui": True},
        {"ready": True, "dcc": "nuke", "host_version": 16, "gui": True},
        {"ready": True, "dcc": "nuke", "host_version": "16.0v9"},
        {"ready": True, "dcc": "nuke", "host_version": "16.0v9", "gui": 1},
    ],
    ids=[
        "ready-false",
        "ready-missing",
        "wrong-dcc",
        "host-version-missing",
        "host-version-not-string",
        "gui-missing",
        "gui-not-boolean",
    ],
)
def test_readiness_probe_requires_true_nuke_output(monkeypatch: pytest.MonkeyPatch, output: dict[str, object]) -> None:
    from dcc_mcp_nuke import _installer

    def open_rest(request, *, timeout):
        request_id = request.headers["X-request-id"]
        return _ReadinessResponse(json.dumps({"request_id": request_id, "output": output}).encode("utf-8"))

    _set_readiness_opener(monkeypatch, _installer, open_rest)

    result = _installer._safe_probe("http://127.0.0.1:17777/mcp", 0.1)

    assert result["success"] is False
    assert result["status"] == "probe_bad_response"


@pytest.mark.parametrize(
    "body,content_type",
    [
        (b'{"request_id":"wrong","output":{"ready":true,"dcc":"nuke"}}', "application/json"),
        (b"not json", "application/json"),
        (b"[]", "application/json"),
        (b'{"request_id":"x","output":[]}', "application/json"),
        (b'{"request_id":"x","output":{"ready":true,"dcc":"nuke"}}', "text/plain"),
    ],
    ids=["request-id-mismatch", "malformed", "non-object", "non-object-output", "non-json-content-type"],
)
def test_readiness_probe_rejects_invalid_success_envelopes(
    monkeypatch: pytest.MonkeyPatch, body: bytes, content_type: str
) -> None:
    from dcc_mcp_nuke import _installer

    _set_readiness_opener(monkeypatch, _installer, lambda request, *, timeout: _ReadinessResponse(body, content_type))

    result = _installer._safe_probe("http://127.0.0.1:17777/mcp", 0.1)

    assert result["success"] is False
    assert result["status"] == "probe_bad_response"


@pytest.mark.parametrize("status_code", [200, 503], ids=["success", "http-error"])
def test_readiness_probe_rejects_oversized_response_without_body(
    monkeypatch: pytest.MonkeyPatch, status_code: int
) -> None:
    from dcc_mcp_nuke import _installer

    body = b"x" * (1_048_576 + 1)
    if status_code == 200:

        def opener(request, *, timeout):
            return _ReadinessResponse(body)
    else:

        def opener(request, *, timeout):
            raise urllib.error.HTTPError(
                request.full_url, status_code, "error", {"Content-Type": "application/json"}, _ReadinessResponse(body)
            )

    _set_readiness_opener(monkeypatch, _installer, opener)

    result = _installer._safe_probe("http://127.0.0.1:17777/mcp", 0.1)

    assert result["success"] is False
    assert result["status"] == "probe_bad_response"
    assert "response" not in result


def test_readiness_probe_preserves_bounded_http_error_status_and_body(monkeypatch: pytest.MonkeyPatch) -> None:
    from dcc_mcp_nuke import _installer

    request_ids = []

    def open_error(request, *, timeout):
        request_id = request.headers["X-request-id"]
        request_ids.append(request_id)
        body = json.dumps({"kind": "not-ready", "message": "not ready", "request_id": request_id}).encode("utf-8")
        raise urllib.error.HTTPError(
            request.full_url, 503, "Service Unavailable", {"Content-Type": "application/json"}, _ReadinessResponse(body)
        )

    _set_readiness_opener(monkeypatch, _installer, open_error)

    result = _installer._safe_probe("http://127.0.0.1:17777/mcp", 0.1)

    assert result == {
        "success": False,
        "status": "probe_http_error",
        "message": "Nuke readiness probe returned an HTTP error.",
        "http_status": 503,
        "response": {"kind": "not-ready", "message": "not ready", "request_id": request_ids[0]},
    }


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "not-ready", "request_id": "wrong"},
        {"kind": "not-ready"},
    ],
    ids=["mismatched", "missing"],
)
def test_readiness_probe_discards_uncorrelated_http_error_body(
    monkeypatch: pytest.MonkeyPatch, body: dict[str, object]
) -> None:
    from dcc_mcp_nuke import _installer

    def open_error(request, *, timeout):
        raise urllib.error.HTTPError(
            request.full_url,
            503,
            "Service Unavailable",
            {"Content-Type": "application/json"},
            _ReadinessResponse(json.dumps(body).encode("utf-8")),
        )

    _set_readiness_opener(monkeypatch, _installer, open_error)

    result = _installer._safe_probe("http://127.0.0.1:17777/mcp", 0.1)

    assert result["status"] == "probe_http_error"
    assert result["http_status"] == 503
    assert "response" not in result


def test_readiness_probe_preserves_http_status_when_error_body_read_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dcc_mcp_nuke import _installer

    class ResetResponse(_ReadinessResponse):
        def read(self, limit: int) -> bytes:
            raise ConnectionResetError("connection reset by peer")

    def open_error(request, *, timeout):
        raise urllib.error.HTTPError(
            request.full_url,
            503,
            "Service Unavailable",
            {"Content-Type": "application/json"},
            ResetResponse(b""),
        )

    _set_readiness_opener(monkeypatch, _installer, open_error)

    result = _installer._safe_probe("http://127.0.0.1:17777/mcp", 0.1)

    assert result == {
        "success": False,
        "status": "probe_http_error",
        "message": "Nuke readiness probe returned an HTTP error.",
        "http_status": 503,
    }


def test_readiness_probe_bypasses_environment_proxies_for_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dcc_mcp_nuke import _installer

    proxy_requests = []

    class ProxyHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            proxy_requests.append(self.path)
            body = b'{"kind":"proxy-used"}'
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args) -> None:
            pass

    proxy = HTTPServer(("127.0.0.1", 0), ProxyHandler)
    proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    proxy_thread.start()

    target_requests = []

    class TargetHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            target_requests.append(self.path)
            body = _ready_response(self.headers["X-Request-ID"])
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args) -> None:
            pass

    target = HTTPServer(("127.0.0.1", 0), TargetHandler)
    target_thread = threading.Thread(target=target.serve_forever, daemon=True)
    target_thread.start()
    proxy_url = f"http://127.0.0.1:{proxy.server_port}"
    monkeypatch.setenv("HTTP_PROXY", proxy_url)
    monkeypatch.setenv("http_proxy", proxy_url)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    try:
        result = _installer._safe_probe(f"http://127.0.0.1:{target.server_port}/mcp", 1.0)
    finally:
        target.shutdown()
        target.server_close()
        target_thread.join()
        proxy.shutdown()
        proxy.server_close()
        proxy_thread.join()

    assert result["success"] is True
    assert target_requests == ["/v1/dcc/nuke/call"]
    assert proxy_requests == []


def test_readiness_probe_does_not_follow_a_redirect_to_another_origin() -> None:
    from dcc_mcp_nuke import _installer

    target_requests = []

    class TargetHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            target_requests.append((self.command, dict(self.headers)))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(_ready_response(self.headers.get("X-Request-ID", "")))

        def log_message(self, _format: str, *_args) -> None:
            pass

    target = HTTPServer(("127.0.0.1", 0), TargetHandler)
    target_thread = threading.Thread(target=target.serve_forever, daemon=True)
    target_thread.start()

    class SourceHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target.server_port}/redirected")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, _format: str, *_args) -> None:
            pass

    source = HTTPServer(("127.0.0.1", 0), SourceHandler)
    source_thread = threading.Thread(target=source.serve_forever, daemon=True)
    source_thread.start()
    try:
        result = _installer._safe_probe(f"http://127.0.0.1:{source.server_port}/mcp", 1.0)
    finally:
        source.shutdown()
        source.server_close()
        source_thread.join()
        target.shutdown()
        target.server_close()
        target_thread.join()

    assert result["success"] is False
    assert result["status"] == "probe_http_error"
    assert result["http_status"] == 302
    assert target_requests == []


def test_readiness_probe_rejects_invalid_utf8_success_body(monkeypatch: pytest.MonkeyPatch) -> None:
    from dcc_mcp_nuke import _installer

    _set_readiness_opener(
        monkeypatch,
        _installer,
        lambda request, *, timeout: _ReadinessResponse(
            b'{"request_id":"'
            + request.headers["X-request-id"].encode("ascii")
            + b'","output":{"ready":true,"dcc":"nuke","note":"\xff"}}'
        ),
    )

    result = _installer._safe_probe("http://127.0.0.1:17777/mcp", 0.1)

    assert result["success"] is False
    assert result["status"] == "probe_bad_response"


def test_readiness_probe_accepts_an_exactly_one_mebibyte_valid_success_body(monkeypatch: pytest.MonkeyPatch) -> None:
    from dcc_mcp_nuke import _installer

    def open_rest(request, *, timeout):
        request_id = request.headers["X-request-id"]
        base = json.dumps(
            {
                "request_id": request_id,
                "output": {
                    "ready": True,
                    "dcc": "nuke",
                    "host_version": "16.0v9",
                    "gui": True,
                    "padding": "",
                },
            },
            separators=(",", ":"),
        ).encode("utf-8")
        body = json.dumps(
            {
                "request_id": request_id,
                "output": {
                    "ready": True,
                    "dcc": "nuke",
                    "host_version": "16.0v9",
                    "gui": True,
                    "padding": "x" * (1_048_576 - len(base)),
                },
            },
            separators=(",", ":"),
        ).encode("utf-8")
        assert len(body) == 1_048_576
        return _ReadinessResponse(body)

    _set_readiness_opener(monkeypatch, _installer, open_rest)

    result = _installer._safe_probe("http://127.0.0.1:17777/mcp", 0.1)

    assert result["success"] is True
    assert result["status"] == "probe_ok"


def test_install_reports_restart_only_from_core_lock_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host_dir = tmp_path / "Nuke16.0v9"
    (host_dir / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}").mkdir(parents=True)
    host = host_dir / ("Nuke16.0.exe" if os.name == "nt" else "Nuke16.0")
    host.write_text("synthetic host", encoding="utf-8")
    profile = tmp_path / "profile"
    monkeypatch.setenv("DCC_MCP_NUKE_PROFILE", str(profile))

    from dcc_mcp_nuke import _installer
    from dcc_mcp_nuke.install_cli import main

    monkeypatch.setattr(
        _installer,
        "inspect_install_root",
        lambda path: {
            "success": True,
            "status": "requires_restart",
            "requires_restart": True,
            "install_root": str(path),
            "locked_path": str(Path(path) / "loaded.pyd"),
        },
    )

    assert main(["install", "--json", "--yes", "--dcc-path", str(host), "--python", sys.executable]) == 50
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "requires_restart"
    assert result["lock"]["locked_path"].endswith("loaded.pyd")
    assert not profile.exists()


def test_uninstall_preserves_a_modified_receipted_plugin_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host_dir = tmp_path / "Nuke16.0v9"
    (host_dir / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}").mkdir(parents=True)
    host = host_dir / ("Nuke16.0.exe" if os.name == "nt" else "Nuke16.0")
    host.write_text("synthetic host", encoding="utf-8")
    profile = tmp_path / "profile"
    monkeypatch.setenv("DCC_MCP_NUKE_PROFILE", str(profile))
    monkeypatch.setenv("DCC_MCP_REGISTRY_DIR", str(tmp_path / "registry"))
    common = ["--json", "--dcc-path", str(host), "--python", sys.executable]

    from dcc_mcp_nuke.install_cli import main

    assert main(["install", *common, "--yes"]) == 40
    installed = json.loads(capsys.readouterr().out)
    receipt_path = Path(installed["receipt_path"])
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    modified = Path(receipt["files"][0]["path"])
    modified.write_text("# operator modification\n", encoding="utf-8")

    assert main(["uninstall", *common, "--yes"]) == 30
    failure = json.loads(capsys.readouterr().out)
    assert failure["verify"]["failure_stage"] == "receipt"
    assert modified.is_file()
    assert receipt_path.is_file()


def test_failed_uninstall_restores_the_receipted_plugin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host_dir = tmp_path / "Nuke16.0v9"
    (host_dir / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}").mkdir(parents=True)
    host = host_dir / ("Nuke16.0.exe" if os.name == "nt" else "Nuke16.0")
    host.write_text("synthetic host", encoding="utf-8")
    profile = tmp_path / "profile"
    profile.mkdir()
    shared_init = profile / "init.py"
    shared_init.write_text("# studio startup\n", encoding="utf-8")
    monkeypatch.setenv("DCC_MCP_NUKE_PROFILE", str(profile))
    monkeypatch.setenv("DCC_MCP_REGISTRY_DIR", str(tmp_path / "registry"))
    common = ["--json", "--dcc-path", str(host), "--python", sys.executable]

    from dcc_mcp_nuke import _installer
    from dcc_mcp_nuke.install_cli import main

    assert main(["install", *common, "--yes"]) == 40
    installed = json.loads(capsys.readouterr().out)
    receipt_path = Path(installed["receipt_path"])
    receipt_before = receipt_path.read_bytes()
    shared_before = shared_init.read_bytes()
    plugin_root = profile / "dcc-mcp-nuke"
    plugin_before = {path.name: path.read_bytes() for path in plugin_root.iterdir()}

    monkeypatch.setattr(
        _installer,
        "_write_text_atomic",
        lambda _path, _content: (_ for _ in ()).throw(OSError("injected shared init failure")),
    )
    assert main(["uninstall", *common, "--yes"]) == 30
    capsys.readouterr()

    assert receipt_path.read_bytes() == receipt_before
    assert shared_init.read_bytes() == shared_before
    assert {path.name: path.read_bytes() for path in plugin_root.iterdir()} == plugin_before


@pytest.mark.skipif(os.name != "nt", reason="Windows standard Nuke discovery")
def test_preflight_discovers_one_standard_windows_nuke_install(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host_dir = tmp_path / "Nuke16.0v9"
    (host_dir / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}").mkdir(parents=True)
    host = host_dir / "Nuke16.0.exe"
    host.write_text("synthetic host", encoding="utf-8")
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.setenv("ProgramW6432", str(tmp_path))
    monkeypatch.setenv("DCC_MCP_NUKE_PROFILE", str(tmp_path / "profile"))

    from dcc_mcp_nuke.install_cli import main

    assert main(["install", "--json", "--python", sys.executable, "--dry-run"]) == 0
    planned = json.loads(capsys.readouterr().out)
    assert planned["plan"]["host_path"] == str(host.resolve())
