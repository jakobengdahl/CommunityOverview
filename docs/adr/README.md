# Architecture Decision Records

This directory holds Architecture Decision Records (ADRs) for the open core:
short, immutable notes that capture a significant technical decision, the context
that forced it, and its consequences.

- One decision per file, numbered `NNNN-kebab-case-title.md`.
- An ADR is a point-in-time record. When a later decision changes course, add a
  new ADR that supersedes the old one rather than rewriting history; mark the old
  one `Superseded by NNNN`.
- ADRs record *decisions*. Normative, evolving contracts live as their own
  documents (e.g. [`../DURABLE_EXECUTION_CONTRACT.md`](../DURABLE_EXECUTION_CONTRACT.md))
  and are linked from the ADR that adopted them.

Planning status (who does the work, when) is tracked outside this repository —
ADRs carry only the technical decision.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-local-durable-execution-store.md) | Default local durable execution store | Accepted |
| [0002](0002-env-backed-secret-provider.md) | Environment-backed default secret provider | Accepted |
| [0003](0003-webxr-immersive-graph-client-spike.md) | WebXR immersive graph client (Quest) — spike | Proposed |
| [0004](0004-webxr-spike-findings-and-phase-2-recommendation.md) | WebXR spike findings and Phase 2 recommendation | Accepted |
| [0005](0005-sessions-may-stage-graph-changes.md) | Sessions may stage graph changes | Accepted |
| [0006](0006-graph-import-replace-mode.md) | Graph import: REPLACE mode over the ExecutionStore seam | Accepted |
| [0007](0007-vector-aware-export-archive.md) | Vector-aware export/import archive | Accepted |
| [0008](0008-node-attachment-storage.md) | Node attachment storage layer and metadata index | Accepted |
| [0009](0009-dual-mode-graph-storage-seam.md) | Dual-mode graph storage: ratify the seam, keep one graph per runtime | Accepted |
| [0010](0010-attachment-content-access-for-agents-and-assistant.md) | Agent and assistant access to node attachment content | Proposed |
| [0011](0011-sandboxed-user-functions.md) | Sandboxed user-defined functions: first contract | Proposed |
| [0012](0012-user-function-isolation.md) | User-function isolation: a hardened-subprocess default runner | Proposed |
| [0013](0013-graph-import-merge-mode.md) | Graph import: MERGE mode beside REPLACE | Accepted |
| [0014](0014-webhook-token-storage.md) | Webhook token storage | Accepted |
| [0016](0016-mcp-2026-07-28-and-skills.md) | MCP 2026-07-28 and skills in three layers | Accepted |
| [0017](0017-gateway-user-assertion.md) | Core learns the user from a signed gateway assertion | Accepted |
