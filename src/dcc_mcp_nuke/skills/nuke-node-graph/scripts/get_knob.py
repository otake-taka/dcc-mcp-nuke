from dcc_mcp_core.skill import skill_entry, skill_error, skill_success

from dcc_mcp_nuke.observation import ObservationError, get_knob


@skill_entry
def main(node_name, knob_name, **_kwargs):
    import nuke  # Lazy import: requires Nuke.

    try:
        return skill_success("Read Nuke node knob", **get_knob(nuke, node_name, knob_name))
    except ObservationError as exc:
        return skill_error("Failed to read Nuke node knob", exc.message, code=exc.code, **exc.details)
