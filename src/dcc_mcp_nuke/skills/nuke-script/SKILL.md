---
name: nuke-script
description: >-
  Host skill - open, inspect, and explicitly save Nuke scripts. Use when
  restoring a known .nk file, checking root settings, Read channels, sampled
  channel statistics or multipart parts, or saving a known path. Not for raw
  Python execution.
license: MIT
compatibility: "Nuke Python API; dcc-mcp-core 0.19+"
allowed-tools: Python
metadata:
  dcc-mcp:
    dcc: nuke
    version: "0.0.0"
    layer: domain
    stage: scene
    search-hint: "nuke script root selected nodes read channels AOV statistics min max mean zero NaN Inf multipart parts open inspect save nk"
    tags: "nuke, compositing, nodes, script"
    tools: tools.yaml
---

# Nuke Script

Use `nuke_script__open_script` to restore an existing absolute `.nk` path. The
tool verifies the active script path, Root frame range, and loaded node count
before reporting success. Opening replaces the current graph, so save any
unsaved work first or explicitly set `discard_unsaved_changes` to `true`.

Use `nuke_script__sample_channel_statistics` for bounded diagnostics. Its
min/max/mean and `all_zero` values describe uniform filtered tile samples; set
the ROI and sample limit explicitly when small or sparse features matter.

Use `nuke_script__inspect_script` to read the current frame, selection, Root
format and allowlisted color-management settings. Its versioned
`observation_digest` includes script path, current frame, selection, and
modified state. Missing or empty script identity makes it partial. Its
`scene_digest` excludes those transient fields and hashes persistent Root and
node knobs using `toScript(False, None)` for all views and key times. Root
`name` is excluded because it stores the script path; the node `selected` knob
is excluded separately. Normalized evaluated Root values are returned
separately and do not define the persistent digest. Each
digest reports `state` as `available` or `partial`; a partial digest includes
exact `omissions` and must not be used as a trustworthy mutation precondition.

Use `nuke_script__list_nodes` to read the complete bounded recursive graph.
Input slots retain their indices and null holes, while outputs identify every
downstream node and input index. An oversized graph returns the structured
`observation_limit_exceeded` error instead of a partial node list. Graph
`complete` describes node/topology completeness independently from digest
state, so a useful complete graph can accompany a partial digest when a custom
knob cannot provide persistent `toScript()` serialization.
