from dcc_mcp_core.skill import skill_entry, skill_error, skill_success

from dcc_mcp_nuke.mutation import connect_input


@skill_entry
def main(destination_path, input_index, source_path, expected_scene_digest, **_kwargs):
    import nuke  # Lazy import: requires Nuke.

    result = connect_input(
        nuke,
        destination_path=destination_path,
        input_index=input_index,
        source_path=source_path,
        expected_scene_digest=expected_scene_digest,
    )
    if result["execution_status"] == "completed" and result["effect_verification"] == "verified":
        action = "Disconnected" if source_path is None else "Connected"
        return skill_success("{} and verified Nuke input".format(action), **result)

    error = result.get("error") or {}
    error_code = error.get("code") or "effect_{}".format(result["effect_verification"])
    response = skill_error("Nuke input mutation was not verified", error_code)
    response["context"] = result
    return response
