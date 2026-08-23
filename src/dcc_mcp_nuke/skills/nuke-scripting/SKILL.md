---
name: nuke-scripting
description: Execute explicitly enabled trusted arbitrary Python on Nuke's main thread from inline source or an approved materialized file.
license: MIT
compatibility: "Nuke Python API; dcc-mcp-core 0.19+"
allowed-tools: Python
metadata:
  dcc-mcp:
    dcc: nuke
    version: "0.0.0"
    layer: domain
    stage: scene
    search-hint: "nuke trusted python scripting execute inline materialized file effect verification"
    tags: "nuke,python,scripting,trusted,mutation"
    tools: tools.yaml
---

# Nuke Scripting

`nuke_scripting__execute_python` runs trusted arbitrary Python on Nuke's main
thread. It is **not a sandbox**: enabled code runs with **actual Nuke process authority**,
including imports and filesystem or network access available to that
process. The provider does not monkeypatch those capabilities.

The provider kill switch is off-by-default for execution (scripting is
disabled). Nuke startup can opt in with the typed
`start_server(scripting_enabled=True)` process API or the strict process
setting `DCC_MCP_NUKE_SCRIPTING_ENABLED=true`; the only other accepted value is
exactly `false`. Tool arguments and caller metadata cannot enable it. File
execution uses the Core-owned `DCC_MCP_SCRIPT_MATERIALIZATION_ROOT` or Core
default materialization root rather than a second provider root framework.

File execution requires an absolute `.py` path and an exact SHA-256 digest.
The provider resolves the path below that root, opens it without following the
final link where the platform supports that flag, validates regular-file and
path identity, then reads and hashes bytes from the single opened file descriptor.
Identity or platform I/O uncertainty fails visibly. This protects
source identity and integrity; it does not make execution a sandbox. Inline
source receives a provider-computed digest. Source text is never returned.

Set `result` to a bounded JSON value. `stdout`, `stderr`, and result data are
bounded and report truncation. Compile, runtime, and `SystemExit` failures are
structured and do not intentionally terminate Nuke. An optional trusted probe
sets its own `result`; equality is `verified`, inequality is `mismatch`, and a
probe/readback failure is `ambiguous`. A completed call without a probe is a
visible outer success with `completed` + `unverified`; it does not claim the
effect. A completed call with a supplied probe that is `mismatch` or
`ambiguous` uses the outer error envelope while preserving both status fields.
A runtime failure without a probe is `failed` + `ambiguous`, because partial
effects may exist. If a runtime failure has a supplied probe, the probe still
runs and determines effect verification while execution remains `failed`.
Predispatch, source, and compile rejection remain `unverified`.

Authentication and the authenticated-principal-bound exact-instance lease are
the Core-owned C1.2b contract. Trusted correlation, timeout/job truth, and
effect transport are the Core-owned C1.3 contract. Production exposure is
qualified only behind C1.2b and C1.3. The current Core
materialization helper supplies a configured root and materialized path, but it
does not satisfy those trust contracts or the provider's required caller-digest
rehash by itself. Until those seams exist, this provider implementation must
not be described as authenticated production exposure or timeout-verified.
Arbitrary Python cannot be safely preempted after dispatch: timeout or
disconnect has an ambiguous effect, must not be labelled cancelled or
successful, and permits no blind replay.
