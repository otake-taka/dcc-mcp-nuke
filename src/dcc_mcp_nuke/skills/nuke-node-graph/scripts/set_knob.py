from dcc_mcp_core.skill import skill_entry, skill_error, skill_success

from dcc_mcp_nuke.mutation import set_knob


@skill_entry
def main(node_path, knob_name, value, expected_scene_digest, component_index=None, **_kwargs):
    import nuke  # Lazy import: requires Nuke.

    result = set_knob(
        nuke,
        node_path=node_path,
        knob_name=knob_name,
        value=value,
        expected_scene_digest=expected_scene_digest,
        component_index=component_index,
    )
    if result["execution_status"] == "completed" and result["effect_verification"] == "verified":
        return skill_success("Set and verified Nuke node knob", **result)

    error = result.get("error") or {}
    error_code = error.get("code") or "effect_{}".format(result["effect_verification"])
    response = skill_error("Nuke node knob mutation was not verified", error_code)
    response["context"] = result
    return response
