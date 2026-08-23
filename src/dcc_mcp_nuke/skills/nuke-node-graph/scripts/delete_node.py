from dcc_mcp_core.skill import skill_entry, skill_error, skill_success

from dcc_mcp_nuke.mutation import delete_node


@skill_entry
def main(node_path, expected_node_identity, expected_scene_digest, **_kwargs):
    import nuke  # Lazy import: requires Nuke.

    result = delete_node(
        nuke,
        node_path=node_path,
        expected_node_identity=expected_node_identity,
        expected_scene_digest=expected_scene_digest,
    )
    if result["execution_status"] == "completed" and result["effect_verification"] == "verified":
        return skill_success("Deleted and verified Nuke node", **result)

    error = result.get("error") or {}
    error_code = error.get("code") or "effect_{}".format(result["effect_verification"])
    response = skill_error("Nuke node deletion was not verified", error_code)
    response["context"] = result
    return response
