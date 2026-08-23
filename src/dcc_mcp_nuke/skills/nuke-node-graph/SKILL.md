---
name: nuke-node-graph
description: >-
  Host skill - inspect exact Nuke nodes and knob state without modifying the
  active graph. Use for typed postcondition readback before or after graph work.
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
