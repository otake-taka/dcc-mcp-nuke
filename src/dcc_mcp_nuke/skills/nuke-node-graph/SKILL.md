---
name: nuke-node-graph
description: >-
  Host skill - inspect exact Nuke nodes and knob state, or perform typed,
  preconditioned node creation, knob, and input mutations with immediate readback.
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

Use `nuke_node_graph__create_node` with an arbitrary exact Nuke class, an exact
desired local name, and an exact recursive Group path (or `Root`). It does not
accept initial knob values; compose the verified result's after digest with
`set_knob` so a partial create is never hidden inside knob setup. Creation
uses the resolved Group's `run` context, reads the desired full path and actual
class back from the current Root graph, and correlates that current node with
the handle returned by `createNode`.

Use `nuke_node_graph__connect_input` with exact destination and source paths and
a nonnegative input index. Pass `source_path: null` to disconnect that slot.
After exact current resolution, the tool validates the destination's
`maximumInputs` and `canSetInput` capability instead of imposing a provider
class or slot allowlist. It calls `setInput` once, requires its boolean success,
then reads the actual current `destination.input(index)` relation back and
correlates all involved handles. It never resolves duplicate local names or
depends on the current Group.

Use `nuke_node_graph__delete_node` with an exact arbitrary recursive node path,
the complete available scene digest, and the exact expected node identity from
the caller's immediately preceding readback. The expected node identity is a
material delete gate: `name`, `full_name`, and `class` must all match the exact
current node before the single `nuke.delete` call. Root deletion is outside this slice.
The tool verifies exact-path absence after the call and does not treat a
different node handle appearing at the same path as verified deletion. It does
not use the return value of `nuke.delete` as readback.

All mutation tools require the complete available `nuke-scene-v1` digest before
resolution and mutation. A mutation exception still triggers bounded readback
and after-digest probes; `mutation_may_have_completed` remains visible. Only
`completed` plus `verified` is outer success. Never blindly retry a result with
`retry_safe: false`; these tools perform no automatic Undo or rollback.
