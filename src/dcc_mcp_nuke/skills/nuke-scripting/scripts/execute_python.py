from dcc_mcp_core.skill import skill_entry, skill_error, skill_success

from dcc_mcp_nuke.scripting import execute_python


@skill_entry
def main(purpose, code=None, file_path=None, sha256=None, verification=None, **_kwargs):
    result = execute_python(
        purpose=purpose,
        code=code,
        file_path=file_path,
        sha256=sha256,
        verification=verification,
    )
    status = result["execution_status"]
    if status in {"rejected", "failed"}:
        error = result.get("error", {})
        return skill_error(
            "Nuke Python execution did not complete",
            error.get("code") or error.get("type") or status,
            execution_error=error,
            **{key: value for key, value in result.items() if key != "error"},
        )
    effect = result["effect_verification"]
    if effect in {"mismatch", "ambiguous"}:
        return skill_error(
            "Nuke Python post-condition was not verified",
            f"effect_{effect}",
            **result,
        )
    if effect == "unverified":
        return skill_success("Executed trusted Python in Nuke; effect is unverified", **result)
    return skill_success("Executed trusted Python in Nuke; effect verified", **result)
