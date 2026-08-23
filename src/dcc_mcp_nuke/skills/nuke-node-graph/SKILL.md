---
name: nuke-node-graph
description: >-
  Host skill - inspect exact Nuke nodes and knob state, or perform one typed,
  preconditioned knob mutation with immediate readback.
license: MIT
compatibility: "Nuke Python API; dcc-mcp-core 0.19+"
allowed-tools: Python
metadata:
  dcc-mcp:
    dcc: nuke
    version: "0.0.0"
    layer: domain
    stage: scene
    search-hint: "nuke node graph knob value expression link animation enum inspect readback"
    tags: "nuke, compositing, nodes, graph, knobs, inspection"
    tools: tools.yaml
---

# Nuke Node Graph

Use `nuke_node_graph__get_knob` with a node full path whenever possible. A
local name is accepted only when it resolves to exactly one recursive node;
duplicates return `ambiguous_node` with candidate full paths.

The result distinguishes unavailable, unsupported, non-finite, partial, and
truncated values. It never serializes arbitrary Python object representations.
Expression and link fields report state only and do not expose executable
expression or link source text.

Use `nuke_node_graph__set_knob` only with an exact full recursive node path and
the complete available `nuke-scene-v1` digest from the intended current scene.
The handler recomputes and validates that digest, then resolves the exact
current knob immediately before its single `setValue` call.
This ordering relies on sync/main affinity and side-effect-free observation;
it does not add a lock. Stale or partial state is rejected without mutation.
The result reports execution separately from readback verification; only
`completed` plus `verified` is outer success. Do not blindly retry when
`retry_safe` is false. This operation does not perform Undo, rollback, or an
automatic retry.

`set_knob` targets recursive nodes returned by `nuke.allNodes`.
Root knob mutation is outside this slice and is not claimed here.

Its availability does not satisfy the separately required Core C1.2b gate.
