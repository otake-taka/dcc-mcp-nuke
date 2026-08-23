from dcc_mcp_core.skill import skill_entry, skill_error, skill_success

from dcc_mcp_nuke.observation import ObservationError, list_nodes


@skill_entry
def main(**_kwargs):
    import nuke  # Lazy import: requires Nuke.

    try:
        return skill_success("Listed Nuke nodes", **list_nodes(nuke))
    except ObservationError as exc:
        return skill_error("Failed to list Nuke nodes", exc.message, code=exc.code, **exc.details)
