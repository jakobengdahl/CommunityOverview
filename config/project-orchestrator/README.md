# Project Orchestrator profile — operator guide

A guided profile for planning and steering a multi-workstream project as a
graph. It is packaged to the draft
[guided profile package contract](../../docs/PROFILE_PACKAGE_CONTRACT.md)
(`profile-package.json` is the inventory) and installs through the existing
[profile mechanism](../../docs/PROFILES.md). The user walkthrough is
[WALKTHROUGH.md](WALKTHROUGH.md).

## Intended outcome

A project office or delivery lead can see, in one graph, how workstreams,
tasks, milestones and deliverables depend on each other, which chain of work
decides the end date, what a slip or a blocking issue does to milestones, and
which risks and decisions need attention, and can draft a dated status update
from that plan.

## Contents

| Role | File | Notes |
| --- | --- | --- |
| schema | `schema_config.json` | 11 domain node types, 11 relationship types with source/target rules, presentation, two built-in agent definitions |
| seed | `graph.json` | Fictional example project "Atlas customer portal relaunch": 43 nodes, 105 edges, four workstreams |
| skill | `skills/critical-path`, `skills/slip-impact`, `skills/status-update` | Loaded in addition to the default skills |
| view | `templates/critical-path.json`, `templates/dependencies-by-workstream.json` | Read-only profile templates (template contract v1) |
| prompt | `prompts/orchestration-prompts.md` | Chat prompts a user types; nothing for an operator to place |
| documentation | `README.md`, `WALKTHROUGH.md`, `MARKETPLACE.md` | Operator guide, walkthrough and worked scenario, listing copy and pilot questions |

The prompt prefix and suffix are in `presentation` in `schema_config.json`; the
agents' task prompts are in `agent_modes.built_in`. No component is absent.

Every record in `graph.json` is fictional example data (tagged `example`). It
names teams and roles, never people, organisations or prices.

## Compatibility

- Tested against the application revision this directory ships with; there is
  no separate release channel yet. Verify by running
  `pytest backend/tests/test_project_orchestrator_profile.py` in the target
  checkout.
- File graph storage via `start-dev.sh`. Other storage backends need the seed
  imported through their own process (see below).
- Requires the default profile's fallbacks only for `federation_config.json`
  and `.env`; no new environment variables, credentials or integrations.
- The views are profile templates; they need the template store, which the
  standard server enables.
- Model support: the skills ask the assistant to add durations along
  dependency chains. Check the worked scenario in WALKTHROUGH.md with the
  model profile you intend to use.

## Permissions

| Component | Reads | Writes | Tools / integrations | Triggers | Network | Credentials |
| --- | --- | --- | --- | --- | --- | --- |
| Critical Path, Slip Impact skills | graph | none | `search_graph`, `get_node_details`, `get_related_nodes` | user request | none | none |
| Status Update skill | graph | one StatusUpdate node and one REPORTS_ON edge, after the user confirms | as above plus `add_nodes` | user request | none | none |
| `dependency-checker` agent definition | graph | proposals only | `GRAPH` | graph events, once an operator creates and enables an Agent node | none | none |
| `status-digest` agent definition | graph | proposals only | `GRAPH` | a schedule, once an operator creates and enables an Agent node | none | none |
| Views | graph (reference insertion) | a session; copy insertion also creates graph nodes | `insert_template` | user request | none | none |

The agent definitions are catalogue entries: shipping them runs nothing.

## Install

Each step says what it changes.

1. **Review** (changes nothing). Check every file against the `sha256` values
   in `profile-package.json`, then read the schema, skills, prompts and agent
   prompts.
2. **Try it in isolation** (changes a local data directory). In a scratch
   checkout with no `data/active/graph.json`:

   ```bash
   ./start-dev.sh --profile project-orchestrator
   ```

   With no active graph and no `--data`, the seed is copied in. Follow
   WALKTHROUGH.md.
3. **Activate for a real target** (changes configuration). Select the profile
   with `--profile project-orchestrator` or point `SCHEMA_FILE` at
   `config/project-orchestrator/schema_config.json`. If an active graph exists
   it is kept as it is and the seed is **not** copied. Never use `--data` or
   copy `graph.json` over a customer's graph: `--data` overwrites the active
   file.
4. **Existing data** (changes graph data, only with explicit authorization).
   The schema replaces the default node types. A graph that already holds
   other node types keeps them, but they no longer appear in the toolbar. To
   add the example project to an existing graph, present it as a separate
   import, get the customer's explicit confirmation, back up the graph, and
   use the existing import operation. Usually a customer wants their own
   project instead of the example.
5. **Agents** (changes graph data: one Agent node each). Only when the
   customer asks for them: create an Agent node in built-in mode with
   `built_in_id` `dependency-checker` or `status-digest`, with
   `autonomy_level` `propose` so every write becomes a proposal a person
   applies. See [EVENT_SUBSCRIPTIONS.md](../../docs/EVENT_SUBSCRIPTIONS.md#agent-modes).

## Validate

- `pytest backend/tests/test_project_orchestrator_profile.py` checks that the
  schema, agents and skills load, the seed matches the schema and holds no
  runtime state, both views are valid and match the seed, the critical path of
  the worked scenario, and the inventory digests.
- After start-up, the toolbar shows the 11 node types and
  `GET /api/templates` (or `list_templates`) lists both views with source
  `profile`.
- Run the worked scenario in WALKTHROUGH.md and compare with its expected
  answers.

## Limitations

- Durations are calendar days and dependencies are finish-to-start only; no
  lags, resource levelling or working calendars.
- Critical-path and slip numbers are computed by the assistant from the graph
  following the skills, not by a dedicated engine. Check them against the
  worked scenario for the model you use.
- The views are snapshots of the example project. For a customer's own
  project, save new templates from their sessions.
- One project per graph is the tested shape; several projects work but the
  skills ask which one when names are ambiguous.

## Disable, remove and recover

- **Disable:** start with another profile. Graph data stays as it is; nodes of
  types the other profile does not declare remain stored.
- **Agents:** disable or delete the Agent nodes; pending proposals can be
  rejected. Removing an `agent_modes` entry makes Agents that reference it
  unavailable.
- **Remove:** delete `config/project-orchestrator/`. This does not remove any
  imported graph data.
- **Recover:** restore the graph backup taken before an authorized import. To
  reset an isolated trial, stop the service, remove `data/active/graph.json`
  and its journal, and start again with the profile.
