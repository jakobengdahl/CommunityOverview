# Documentation Index

This folder holds the project's long-form documentation. Each document is tagged
with one status so a reader (human or agent session) knows how to trust it:

- **Current** — describes the system as it is today, or an active process/guide.
  Safe to rely on when working in the code.
- **Design (target state)** — a plan or enablement proposal for work that is not
  yet fully implemented. Describes *desired* behaviour, not present behaviour.
- **Historical** — a record of an earlier design or a past change. Kept for
  context; the system has since moved on. Do not treat as current-state.

For the working structural backlog (desired changes to the repo itself, not a
description of the system) see [`../STRUCTURE_REVIEW.md`](../STRUCTURE_REVIEW.md).
Open small fixes live in the planning graph; [`../SMALL_FIXES.md`](../SMALL_FIXES.md)
is a historical archive.

---

## Current

| Document | Covers |
|---|---|
| [Threat models](governance/threat-models/README.md) | Trust boundaries, security review template and surface models |
| [security/incident-procedure.md](security/incident-procedure.md) | Security incident triage, containment and the CRA Art. 14 / GDPR Art. 33-34 reporting timelines |
| [security/product-liability.md](security/product-liability.md) | Working note on the EU Product Liability Directive 2024/2853 and the Swedish act for software (not legal advice) |
| [USER_GUIDE.md](USER_GUIDE.md) | End-user walkthrough of every user-facing feature |
| [PROFILES.md](PROFILES.md) | Configuration profiles: node types, presentation, env |
| [ICONS.md](ICONS.md) | Icon-name reference for node-type definitions |
| [THEMING.md](THEMING.md) | The web UI's design tokens and per-deployment theme overrides |
| [I18N.md](I18N.md) | UI translation fallbacks, adding a language, the English-only lock |
| [DATA_MANAGEMENT.md](DATA_MANAGEMENT.md) | How graph data files are stored and loaded |
| [DEMO_GRAPHS.md](DEMO_GRAPHS.md) | Resetting a demo graph, saving it as named versions and recreating them |
| [PERSISTENCE_BACKENDS.md](PERSISTENCE_BACKENDS.md) | The storage seam: what a persistence backend implements, and how mutations reach it |
| [EVENT_SUBSCRIPTIONS.md](EVENT_SUBSCRIPTIONS.md) | Webhook / graph-mutation event system |
| [RUNTIME_EXTENSION_HOOKS.md](RUNTIME_EXTENSION_HOOKS.md) | Mutation policy, execution admission, runtime observation and external delivery contracts |
| [AGENT_SCHEDULING.md](AGENT_SCHEDULING.md) | Time-based agent schedule triggers |
| [USER_FUNCTION_CONTRACT.md](USER_FUNCTION_CONTRACT.md) | Sandboxed user-defined functions: manifest, broker protocol, grants, limits, run records (draft contract) |
| [FEDERATED_GRAPH_DESIGN.md](FEDERATED_GRAPH_DESIGN.md) | Federation design and its implementation status |
| [MULTI_USER_SESSIONS_DESIGN.md](MULTI_USER_SESSIONS_DESIGN.md) | Shared-session design and implementation record (implemented) |
| [SESSION_WRITE_PATH_INVENTORY.md](SESSION_WRITE_PATH_INVENTORY.md) | Inventory of session write paths and in-process state reads (multi-instance groundwork) |
| [SESSION_OVERLAY_CONTRACT.md](SESSION_OVERLAY_CONTRACT.md) | Staged editing in a session: entity revisions, the layer, composed reads, merge (draft contract) |
| [CAPACITY.md](CAPACITY.md) | What one instance holds and costs, measured — plus the multi-instance acceptance criteria |
| [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md) | Provider-agnostic guide for deploying the app |
| [DEPLOYMENT_CONTRACT.md](DEPLOYMENT_CONTRACT.md) | App-repo ↔ infra-repo artifact contract |
| [DEPLOYMENT_AND_CONCURRENCY_ANALYSIS.md](DEPLOYMENT_AND_CONCURRENCY_ANALYSIS.md) | GraphStorage thread/process-safety design |
| [mcp-oauth-gateway.md](mcp-oauth-gateway.md) | The OAuth 2.1 gateway service that fronts the MCP endpoint |
| [SSPCloud-setup.md](SSPCloud-setup.md) | Getting started on SSPCloud with the stat-metadata profile |
| [SKILL_EVALUATION.md](SKILL_EVALUATION.md) | Measuring the AI assistant's skill loading, instruction following and tool execution across providers |
| [MANUAL_TESTING.md](MANUAL_TESTING.md) | Manual verification checklist before `main` → `preview` |
| [TEST_PLAN.md](TEST_PLAN.md) | Manual test plan for features on `main` not yet in `preview` |

## Design (target state)

| Document | Covers |
|---|---|
| [PROFILE_PACKAGE_CONTRACT.md](PROFILE_PACKAGE_CONTRACT.md) | Draft guided profile package contract |
| [COMMAND_BOX_DESIGN.md](COMMAND_BOX_DESIGN.md) | Unified command box placement, suggestions, keyboard and accessibility interaction design (approved; registry, providers and chat composer implemented) |
| [CORE_RUNTIME_AND_EXTENSION_ENABLEMENT.md](CORE_RUNTIME_AND_EXTENSION_ENABLEMENT.md) | Public-core enablement plan for standalone/embedded/extensible runtime modes |
| [CORE_ENABLEMENT_IMPLEMENTATION_PLAN.md](CORE_ENABLEMENT_IMPLEMENTATION_PLAN.md) | Concrete implementation slices for the runtime/extension enablement above |
| [PLUGIN_RUNTIME_CORE_ENABLEMENT.md](PLUGIN_RUNTIME_CORE_ENABLEMENT.md) | Generic core work to load, discover, and manage plugins at runtime |
| [design/NODE_VISUAL_RULES.md](design/NODE_VISUAL_RULES.md) | Proposed node shape and sticker rules, precedence and compatibility |
| [design/ard-discovery.md](design/ard-discovery.md) | Publishing the MCP server and its skills in an ARD manifest at `/.well-known/ard.json`, per discovery mode |
| [design/mcp-attachment-public-read.md](design/mcp-attachment-public-read.md) | Security spec for opt-in anonymous read of attachment text over MCP: settings, limits, fail-closed boot rules, threat model, test plan |
| [specs/mcp-oauth-gateway-connector-auth.md](specs/mcp-oauth-gateway-connector-auth.md) | Spec for Claude and ChatGPT connector auth in the OAuth gateway: metadata, client registration, tokens, pluggable identity providers, mixed mode, verified identity in core, threat model, rollout |

## Historical

| Document | Covers |
|---|---|
| [expert-agents-implementation-plan.md](expert-agents-implementation-plan.md) | Earlier expert-agent design; only partly built (see its header note) |
| [MIGRATION_NOTES.md](MIGRATION_NOTES.md) | Record of the deployment-model refactor that moved orchestration to the infra repo |
| [sprint_documentation/](sprint_documentation/) | Stockholm-Sprint metadata-prototype user stories and plans |
