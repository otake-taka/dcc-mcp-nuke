from dcc_mcp_core.skill import skill_entry, skill_error, skill_success

from dcc_mcp_nuke.observation import ObservationError, inspect_script


@skill_entry
def main(**_kwargs):
    import nuke  # Lazy import: requires Nuke.

    try:
        return skill_success("Inspected Nuke script", **inspect_script(nuke))
    except ObservationError as exc:
        return skill_error("Failed to inspect Nuke script", exc.message, code=exc.code, **exc.details)
