from dcc_mcp_core.skill import skill_entry, skill_error, skill_success

from dcc_mcp_nuke.mutation import create_node


@skill_entry
def main(node_class, node_name, parent_path, expected_scene_digest, **_kwargs):
    import nuke  # Lazy import: requires Nuke.

    result = create_node(
        nuke,
        node_class=node_class,
        node_name=node_name,
        parent_path=parent_path,
        expected_scene_digest=expected_scene_digest,
    )
    if result["execution_status"] == "completed" and result["effect_verification"] == "verified":
        return skill_success("Created and verified Nuke node", **result)

    error = result.get("error") or {}
    error_code = error.get("code") or "effect_{}".format(result["effect_verification"])
    response = skill_error("Nuke node creation was not verified", error_code)
    response["context"] = result
    return response
