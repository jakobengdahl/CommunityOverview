# Configuration Profiles

Configuration profiles allow you to run the application with different metadata models, presentation settings, and environment variables. Each profile is a directory under `config/` that can override the default configuration.

For the proposed guided profile package format, see the
[draft package contract](PROFILE_PACKAGE_CONTRACT.md). It does not add an installer.

## Directory Structure

```
config/
  default/                    # Base profile (always required)
    schema_config.json        # Node types, relationships, presentation
    federation_config.json    # Federation topology
    .env.example              # Template for environment variables
    .env                      # Secrets (git-ignored)
    skills/                   # Skills loaded for all profiles (fallback)
      impact-analysis/        # Generic graph dependency impact analysis
        SKILL.md
  stat-metadata/              # European Statistical System metadata profile
    schema_config.json        # ESS node types (NSIs, programmes, datasets, variables…)
    graph.json                # ESS seed data
    skills/                   # ESS-specific skills (supplement default skills)
      graph-analysis/         # Generic graph pattern analysis
        SKILL.md
      gsim-lineage-impact/    # GSIM lineage tracing and change impact assessment
        SKILL.md
  project-orchestrator/       # Guided profile: multi-workstream project planning
    profile-package.json      # Package inventory with file digests
    schema_config.json        # Project, workstream, task, milestone, risk… types
    graph.json                # Fictional example project
    skills/                   # Critical path, slip impact, status update
    templates/                # Read-only views: critical path, dependencies
    README.md                 # Operator guide (plus WALKTHROUGH.md)
  demo/                       # Fictional nature trust asset and risk register
    schema_config.json        # The default node types with demo colours
    graph.json                # Fictional seed: every node type, a collection
    session_layer.json        # Example changes to stage in a session layer
  scb/                        # SCB (Statistics Sweden) profile
    schema_config.json        # Custom metadata model
    .env                      # Profile-specific secrets (git-ignored)
  test/                       # Test profile
    schema_config.json        # Minimal config for testing
```

## Using Profiles

Start the application with a specific profile using `--profile`:

```bash
# Use the default profile
./start-dev.sh

# Use the SCB profile
./start-dev.sh --profile scb

# Combine with language and data options (--lang is currently inert; the UI
# is temporarily locked to English — see docs/USER_GUIDE.md#language)
./start-dev.sh --profile scb --lang sv --data data/examples/scb-seed.json
```

## File Resolution (Fallback Chain)

Each profile only needs to contain files that differ from the default. Missing files are resolved from `config/default/`:

```
Profile file exists?  →  Use profile file
        ↓ no
Default file exists?  →  Use default file
        ↓ no
       Use code defaults
```

For example, an SCB profile with only `schema_config.json` will use:
- `config/scb/schema_config.json` for the metadata model
- `config/default/federation_config.json` for federation (fallback)

## Environment Variable Fallback

Environment variables follow a similar fallback chain, with existing variables never overridden:

```
Caller environment (highest priority)
  → config/<profile>/.env
    → config/default/.env
      → .env (project root, lowest priority)
```

## Creating a New Profile

### 1. Create the profile directory

```bash
mkdir config/my-profile
```

### 2. Create `schema_config.json`

The schema config defines the metadata model. It has two main sections:

```json
{
  "schema": {
    "node_types": { ... },
    "relationship_types": { ... }
  },
  "presentation": {
    "title": "My Knowledge Graph",
    "introduction": "Welcome text shown in the chat.",
    "colors": { ... },
    "prompt_prefix": "System prompt context for the AI assistant.",
    "prompt_suffix": "Reminders appended to the AI system prompt.",
    "default_language": "en"
  },
  "ui": {
    "ai_assistant": {
      "default_collapsed": false
    }
  }
}
```

### 3. Define node types

Each node type has the following fields:

```json
{
  "MyNodeType": {
    "fields": ["name", "description", "summary", "tags", "subtypes"],
    "category": "domain",
    "description": "Human-readable description of this node type",
    "color": "#3B82F6",
    "icon": "PersonFill"
  }
}
```

| Field | Required | Description |
|-------|----------|-------------|
| `fields` | No | List of fields for this type. Defaults to `["name", "description", "summary"]` |
| `category` | No | `"domain"` (default) or `"system"`. Domain types appear in the toolbar |
| `description` | No | Describes the node type. Shown in MCP instructions to AI clients |
| `color` | No | Hex color code for UI display. A declared color is authoritative: it takes precedence over the built-in color a known type name would otherwise get, so a profile can recolor `Actor`, `Capability`, `Theme` and the other built-in types. Omitted, it defaults to `#9CA3AF` (gray) — the built-in colors only cover type names a profile does not declare at all. Note that a `presentation.colors` entry for the same type overrides this value on the canvas and on the other node-scoped surfaces (the create/edit/detail dialogs, node history, chat type chips); the toolbar, search results and the node-type statistics lists use this value directly (see the presentation section below) |
| `icon` | No | Bootstrap Icon name for the toolbar (e.g. `"DatabaseFill"`, `"PeopleFill"`). Omitted or unregistered names fall back to the built-in icon for known type names, otherwise to a neutral circle |
| `static` | No | If `true`, nodes of this type cannot be created via the chat. Used for system types |
| `ui_form` | No | Specialized creation dialog. `"skill"` opens the SKILL.md-compatible form |
| `labels` | No | Localized display names for this node type, keyed by language code (e.g. `{"sv": "Aktör"}`). Its live effect is on **search**: every label value, in every language, is joined into the type's lexical search text, so a query like `aktör` matches nodes of that type — in local and in federated results alike (see `backend/DEVELOPMENT.md`). Removing a label narrows search silently. As a *display* name it is looked up by the active UI language — always `en` while the UI is locked to English (see above) — so an `en` entry does render as the type name in search results and the metamodel explorer, while entries for other languages stay dormant until language switching returns; whenever the active language has no entry the path falls back to the raw type name. No shipped profile declares an `en` label, so none shows a translated type name today. The metamodel explorer's `Label (sv)` column is separate: it always shows the `sv` entry whatever the UI language, and `—` when unset |
| `context_menu` | No | Array of extra items for the right-click context menu (see below) |
| `allows_attachments` | No | `true` marks this node type as accepting file attachments. Defaults to `false`. Returned by `get_schema` on every node type, so clients can read it unconditionally. Per [ADR 0008](adr/0008-node-attachment-storage.md) section 7 it gates uploads only — listing, downloading and deleting files already attached stay available, so turning it back off never strands them. Uploads to a type without it answer `422 attachments_not_allowed`; the endpoints are listed in `backend/DEVELOPMENT.md` (*Node attachments*) |

**A malformed node type is dropped on its own.** These fields are validated
per node type when the profile loads. A value of the wrong type for any of them
— `"allows_attachments": "ture"`, a `null`, a list where a bool belongs — drops
that one node type and logs a warning naming the type and the field; the
profile's other node types and its relationship types still load, and the
profile behaves as if the dropped type were not declared. Nothing else
reports the dropped type, so check the startup log after editing. Boolean
fields do accept the usual spellings (`true`, `"true"`, `"yes"`, `1`), so only
genuinely unparseable values trip this.

Every node — regardless of its type or its `fields` list — also carries a
universal `aliases` field: a list of alternative names/synonyms. Aliases are
editable in every node editor and are matched during search (ranked just below
a node's real name, above tags and descriptions), so a node can be found by an
abbreviation or alternate spelling. You do not need to list `aliases` in a
node type's `fields` array; it is always available, just like `tags` and
`subtypes`.

See [`docs/ICONS.md`](ICONS.md) for the full, up-to-date list of icon names
you can choose from — grouped by theme (people & organizations, statistics,
documents, security, technology, and more) — plus the process for
registering an icon that isn't in that list yet.

Icons can only be selected from names already registered in
`frontend/web/src/components/FloatingToolbar.jsx` (`ICON_REGISTRY`) — this
list is fixed at deployment time, so a config alone cannot introduce a brand
new icon; see `docs/ICONS.md` for how to add one.

#### Context menu items

You can add custom right-click menu items per node type using `context_menu`. Each item has a `label`, an optional `icon` (emoji), and an `action`:

```json
{
  "MyNodeType": {
    "context_menu": [
      {
        "label": "Open in tool",
        "icon": "🔗",
        "action": { "type": "open_url", "url": "https://example.com/{identifier}" }
      },
      {
        "label": "Run analysis",
        "icon": "⚡",
        "action": { "type": "callback", "name": "run_analysis" }
      }
    ]
  }
}
```

| Action type | Description |
|-------------|-------------|
| `open_url` | Opens a URL in a new tab. Use `{field}` in the URL to substitute node field values. |
| `callback` | Fires `onContextMenuAction(name, nodeId, nodeData)` in `App.jsx`. Wire new actions there. |

### 4. Define relationship types

```json
{
  "relationship_types": {
    "BELONGS_TO": {
      "description": "Belongs to (actor belongs to organization)"
    },
    "PRODUCES": {
      "description": "Produces (initiative produces resource)"
    }
  }
}
```

A relationship type may limit which node types it connects with `source_types`
and `target_types` (node type or subtype names; an empty list or `*` allows
any). `schema.relationship_rules` says what a write that breaks such a limit
meets:

| Value | Effect |
|---|---|
| `warn` (default) | The edge is saved. The write result carries `warnings`, each with `code: "relationship_rule"`, the edge, its endpoints and a `message` (at most 20), and `warning_count`, the total. |
| `block` | The write is refused. |

```json
{
  "schema": {
    "relationship_rules": "block",
    "relationship_types": {
      "IMPLEMENTS": {
        "source_types": ["Initiative"],
        "target_types": ["Legislation"]
      }
    }
  }
}
```

The setting covers creating and updating edges, changing a node's subtypes,
staged sessions and their merge, and graph import and merge import. Imports,
staged merges and template insertion do not list warnings; in both modes
`GET /api/meta/relationship-applicability/audit` and the MCP tool
`audit_relationship_applicability` list every edge that breaks a rule. The web
app's relationship type pickers offer only the types that fit. An unknown
value is logged at startup and read as `warn`.

**Content warnings.** The metamodel explorer's **Warnings** tab,
`GET /api/meta/content-warnings` and the MCP tool `list_content_warnings` list
what in the graph deviates. The list is computed when it is asked for, covers
only what the caller may see, skips archived content and system nodes, and
changes nothing.

| Check | Level | Lists |
|---|---|---|
| `relationship_rule` | `fix` | Edges outside `source_types`/`target_types` |
| `missing_node` | `fix` | Edges to a node that is not in the graph. Left out for a caller whose access is limited to some graphs |
| `unknown_node_type` | `fix` | Nodes whose type is not in the schema |
| `unknown_relationship_type` | `fix` | Edges whose type is not in the schema |
| `duplicate_name` | `review` | Nodes of one type that share a name or alias, ignoring case and spacing |
| `missing_description` | `review` | Nodes without a description |
| `no_connections` | `review` | Nodes without an edge to a node the caller can see |

All checks run by default. Switch one off with `schema.content_checks`; an
unknown name or a value other than `true`/`false` is logged at startup and
ignored:

```json
{ "schema": { "content_checks": { "missing_description": false } } }
```

### 5. Configure presentation

The presentation section controls the UI and AI behavior:

```json
{
  "presentation": {
    "title": "My Knowledge Graph",
    "introduction": "Welcome text.\n\nCan contain multiple paragraphs.",
    "colors": {
      "MyNodeType": "#3B82F6"
    },
    "prompt_prefix": "You are a knowledge agent for my domain...",
    "prompt_suffix": "Always confirm before making changes.",
    "coverage_description": "Covers national agencies well; regional bodies are sparse.",
    "default_language": "en",
    "default_chat_collapsed": false,
    "first_run_guide": true,
    "expand_neighbour_threshold": 15,
    "powered_by_link": true
  }
}
```

| Field | Description |
|-------|-------------|
| `title` | Application title shown in the header |
| `introduction` | Welcome text in the chat. If it contains newlines, it's used as the complete welcome message |
| `colors` | Color overrides per node type (supplements schema colors) |
| `prompt_prefix` | Injected at the start of the AI system prompt |
| `prompt_suffix` | Appended to the AI system prompt |
| `coverage_description` | Optional short text on what this graph covers well and what it does not (default empty). When set, it is added to both the in-app chat prompt and the MCP server instructions, and `describe_graph` returns it as `coverage_description`. Both assistants are told to base claims about what the graph contains on this text plus their actual search results, and to say when coverage is uncertain. Unset or empty changes nothing; a non-string value is ignored with a warning |
| `default_language` | Default UI language (`"en"` or `"sv"`) |
| `default_chat_collapsed` | Whether the assistant panel starts collapsed for a visitor with no stored preference of their own (default `false`, i.e. open). A visitor's own explicit open/collapse choice, once made, is stored in their browser and takes precedence over this on every later visit until they reset it |
| `first_run_guide` | Whether the web UI shows its short first-run guide over an empty canvas and offers **Getting started** in the session menu (default `true`). Set `false` for an installation that does its own onboarding |
| `expand_neighbour_threshold` | How many new cards expanding a card adds without asking (default `15`). Past it the web UI asks whether to add all, the first that many, or those linked by chosen relationship types. A value that is not a positive integer falls back to the default with a warning |
| `powered_by_link` | Whether the web UI's main menu (☰) ends with a small **Powered by CommunityOverview — open source** link to the public repository, with the app version (default `true`). Set `false` to hide it |
| `theme` | Optional look of the installation: the web UI's colour tokens for dark and the light scheme (such as `accent`, `surface_app`, `text`, `light_surface_app`), and the product `name`, `logo` and `favicon` shown in the header, sign-in page, browser tab, web app manifest and exported file names (see [THEMING.md](THEMING.md)). An unknown key or an invalid value is skipped with a warning; a text colour below 4.5:1 on its surface warns at start-up |
| `skills_config` | Skills loader settings (see below) |

The optional top-level `ui.ai_assistant.default_collapsed` boolean controls the
assistant's initial state for browsers that have not made a choice. It defaults
to `false`, preserving the expanded assistant. Expanding or collapsing the
assistant stores a browser-local preference under
`community-graph:ui:ai-assistant-collapsed`; that preference takes precedence
over profile configuration on later visits. It does not require an account and
does not affect deployments where the assistant is unavailable.

#### Model profiles

`model_profiles` is an optional top-level section in `schema_config.json`. If omitted or empty, the application keeps the legacy single-provider behavior (`LLM_PROVIDER`, `LLM_MODEL`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`). If configured, each enabled chat request and background agent resolves to a named profile; agents may set `metadata.model_profile_id`, while chat users can select profiles in the UI when selection is enabled.

```json
{
  "model_profiles": {
    "selection_enabled": true,
    "profiles": [
      {
        "id": "fast-openai",
        "name": "Fast OpenAI",
        "provider": "openai",
        "model": "gpt-4o-mini",
        "default": true,
        "credential_ref": "OPENAI_API_KEY"
      },
      {
        "id": "local-llm",
        "name": "Local OpenAI-compatible LLM",
        "provider": "openai",
        "model": "qwen2.5-coder",
        "endpoint": "http://localhost:8080/v1",
        "credential_ref": "LOCAL_LLM_API_KEY"
      }
    ]
  }
}
```

Rules:
- exactly one configured profile must be `default: true`, and it must be enabled
- `credential_ref` is an environment variable name, never an inline API key
- the public capabilities API only exposes enabled profile id/name/provider/model/default, never credentials or endpoints
- `provider: "openai"` supports OpenAI-compatible endpoints via `endpoint`
- `options.max_tokens` (a JSON integer) sets the completion token limit for chat and agent calls with this profile. It takes precedence over the `LLM_MAX_TOKENS` environment variable, which takes precedence over the default of 16000. An invalid or non-positive value falls back to the default with a warning. Lower it for a model that rejects the default as too large. The Claude provider caps the limit to what the installed Anthropic SDK allows without streaming, with a warning
- `options.enable_thinking: false` sends `chat_template_kwargs: {"enable_thinking": false}` on requests to an OpenAI-compatible model that would otherwise spend its token limit on reasoning. It takes precedence over the `LLM_ENABLE_THINKING` environment variable, so `true` here keeps thinking on for this profile. The Claude provider never sends it

#### Agent modes

`agent_modes` is an optional top-level section in `schema_config.json` listing
the built-in agent definitions and the managed external connectors that Agent
nodes may reference (see
[EVENT_SUBSCRIPTIONS.md](EVENT_SUBSCRIPTIONS.md#agent-modes)). The default
profile ships one built-in definition.

```json
{
  "agent_modes": {
    "built_in": [
      {
        "id": "graph-reviewer",
        "name": "Graph reviewer",
        "description": "Reviews new and changed nodes and proposes fixes.",
        "task_prompt": "Review the node in the event ...",
        "mcp_integration_ids": ["GRAPH"],
        "capabilities": ["graph.read", "graph.propose", "trigger:event"]
      }
    ],
    "external_connectors": [
      {"id": "hosted-runtime", "name": "Hosted runtime", "capabilities": ["graph.write"]}
    ]
  }
}
```

Rules:
- ids are unique within each list: a letter or digit, then letters, digits, `_`, `.` or `-` (at most 100 characters)
- a capability is a letter followed by letters, digits, `_ . : -` (at most 64 characters)
- unknown keys are refused, so a connector entry cannot carry a credential; an Agent node holds the credential's `secret://<connector-id>/<name>` reference (see [EVENT_SUBSCRIPTIONS.md](EVENT_SUBSCRIPTIONS.md#credentials)), so a connector external agents use needs an id that fits its segment grammar
- `enabled: false` keeps an entry out of the choices and makes Agents referencing it unavailable; removing it does the same

#### Skills configuration

Skills are SKILL.md-format instructions injected into the AI agent's system prompt at startup. They tell the agent *how* to perform specific tasks.

**Default skills** live in `config/default/skills/` and are always loaded (for every profile). **Profile skills** are loaded in addition when that profile is active. Set `skills_config.skills_dir` in the profile's `schema_config.json` to point to the profile's skills directory:

```json
{
  "presentation": {
    "skills_config": {
      "skills_dir": "config/my-profile/skills"
    }
  }
}
```

Structure the directory as `skills/<skill-name>/SKILL.md`. Each file uses YAML frontmatter + Markdown body:

```markdown
---
name: My Skill
description: Short description of what this skill does.
when-to-use: Use when the user asks to do X.
allowed-tools: search_graph get_related_nodes add_nodes
effort: low
version: "1.0"
---

## Steps
1. ...

## Output format
...
```

| Frontmatter field | Description |
|-------------------|-------------|
| `name` | Required. Human-readable skill name |
| `description` | Short summary shown in skill listings |
| `when-to-use` | Instructs the AI when to activate this skill |
| `allowed-tools` | Space-separated list of tool names the skill may use |
| `effort` | `low`, `medium`, or `high` — indicates task complexity |
| `version` | Version string for tracking changes |

**Full `skills_config` options:**

```json
{
  "skills_config": {
    "skills_dir": "config/my-profile/skills",
    "allow_external_skills": true,
    "trusted_domains": ["github.com", "raw.githubusercontent.com", "agentskills.io"],
    "cache_ttl_seconds": 3600,
    "max_skill_content_bytes": 50000,
    "max_skill_body_chars": 8000,
    "mcp": {"enabled": false, "fallback": true, "ttlMs": 0, "cacheScope": "private",
            "graphSemantics": {"ttlMs": 0, "cacheScope": "private"}}
  }
}
```

The optional `skills_config.mcp` section controls the MCP skills extension.
`enabled` defaults to `false`; when enabled, clients can discover the core
working-method skill and a graph-semantics skill and read their files through MCP resources. The latter describes the loaded schema: node types, fields, declared subtypes, relationships, vocabularies, language policy and prompt prefix. It contains no graph data. Its snapshot date is a deterministic identifier derived from the schema, not a modification time; content statistics are available through `describe_graph`. `ttlMs` is a
non-negative freshness hint in milliseconds (default `0`), and `cacheScope` is
`private` (the default) or `public`. Use `private` whenever content or access
can vary between callers. Besides the built-in skills, the server serves
Skill nodes from the graph (see below); `create_app` does not accept additional providers. Third-party and remote
providers are planned for a follow-up slice. The configured cache scope is used
as supplied; it is not automatically changed for additional providers. `graphSemantics.ttlMs` and `graphSemantics.cacheScope` independently configure the schema skill, with the same defaults and validation as the working-method hints. Modern clients receive per-skill hints in the list and get results.
The default authorization hook permits configured public cache scopes; custom
authorization hooks and additional providers use private scope because access may vary
between callers. The extension, resources and fallback tools check graph read
access on every request. These cache hints do not replace authorization or
verification of file digests.

With MCP skills enabled, `refresh_skills` rebuilds the catalog after an admin
authorization check. Its per-skill results include the frontmatter metadata version,
or a SHA-256 version derived from the sorted file manifest when none is supplied.
The manifest includes the file digests. A change in file names or digests publishes one standard
`notifications/resources/list_changed` event to each `subscriptions/listen`
subscriber. The publisher uses an in-process bus; clients must refresh their
catalog and cannot assume every host reacts to changes. The `fallback` setting
(default `true`) adds `list_skills` and `get_skill` tools for clients without
the skills extension; `get_skill` accepts a skill URI and an optional relative
file path. Set `fallback` to `false` to omit those tools. They use the same
validated snapshot and access checks as the extension.
Skills with more than 512 files, more than 16 MiB, or rejected content prevent
startup; files are sanitized before their digests are calculated.

#### Skill nodes as MCP skills

With MCP skills enabled, each non-archived Skill node with `metadata.content` is
served as a skill: the content (frontmatter replaced) is the `SKILL.md` body;
the frontmatter holds the hyphenated node name, description (or `when_to_use`),
`allowed_tools` and `metadata` (`node-id`, `revision`, `version`).
`metadata.discoverable: true` also lists the skill in a `public` ARD manifest
when an anonymous caller may read it (see
[ARD discovery](#ard-discovery-discovery_configjson)).
`metadata.skill_path` sets the URI path (`team/review` serves
`skill://team/review/SKILL.md`). With MCP attachment reading enabled, UTF-8
text attachments are served as `references/<filename>`. Nodes are validated and
sanitised like built-in skills, but an invalid node, or one whose name or path
is in use, is skipped with a warning; the node already served keeps a clashing
path, so after a restart all clashing nodes are withheld. A caller sees a
node's skill under the node-read access rules; attachment files also need
`read_node_attachment`'s grants and narrowing, and their reads and refusals are
audited with the outcomes `read_node_attachment` records. Graph skills make
every skill `cacheScope: private`. Skill node changes (create, update, archive,
delete, import, merge or a whole-graph reload) apply without a restart: the
catalogue is rebuilt off the request path, at most once a second, with the same
notifications as `refresh_skills`, and a rebuild that fails keeps the previous
catalogue served and is retried. An archived or deleted node is hidden at once. Agents and expert agents
(`skill_node_ids`, no `skills_urls` needed) read Skill nodes through the same
provider, also with MCP skills disabled.

`metadata.locked: true` on a Skill node locks it against agents. Only a
person may set or clear the flag; an agent actor (an agent run, the in-app
chat or kiosk assistant, even for an action the person confirmed, an MCP client, or a request actor of type `agent` or `ai`) is refused with `skill_locked`
when it would update, delete, archive, unarchive or add or delete attachments
of a locked node, or set or clear the flag on any Skill node. The same check
runs on direct writes, batch updates, staged writes, session merges, adoption
and merge or replace imports. A node the caller cannot see stays not-found, so
the refusal never reveals a hidden locked node. On a name or path clash a
locked node is served instead of unlocked ones; clashing locked nodes are
withheld like any other clash.

Skills can also be loaded from external URLs via `skills_urls` on expert agent configs, or fetched from GitHub repos by pointing to the repo URL.

`trusted_domains` is necessary but not sufficient. Every skill URL is also
checked against the same SSRF address guard the webhook, image-ingest and
agent-fetch paths use: a hostname that resolves to a private, loopback,
link-local, CGNAT or reserved address is refused even when its domain is
allowlisted, and there is no config override. A SKILL.md served from an
internal host is therefore not a supported configuration. Redirects are not
followed automatically — each hop must satisfy both `trusted_domains` and the
address guard, so an allowlisted host cannot redirect a fetch off the
allowlist or inward.

**Shipped skills:**

| Skill | Profile | Description |
|-------|---------|-------------|
| Impact Analysis | default (and profiles without their own `skills_dir`) | Traces which nodes depend on a given node and assesses what would be affected by a change. Uses standard graph tools only. |
| Graph Analysis | stat-metadata | Analyses graph patterns, clusters, hub nodes, and non-obvious connections. |
| GSIM Lineage & Change Impact | stat-metadata | Traces data lineage through the GSIM metadata chain and assesses impact of classification/code list version changes. Uses `get_lineage`, `assess_change_impact`, `get_impact_report`. |
| Critical Path | project-orchestrator | Computes the critical path to a milestone and the slack of near-critical work from `DEPENDS_ON` edges and `duration_days`. Read-only. |
| Slip Impact | project-orchestrator | Works out which milestones move, and by how much, when a task slips or an issue blocks it. Read-only. |
| Status Update | project-orchestrator | Drafts a RAG status update from the plan and records it as a `StatusUpdate` node only after the user confirms. |

#### Skill node type and creation form

Any schema node type with `"ui_form": "skill"` uses the SKILL.md-compatible creation dialog instead of the generic node form. The dialog provides fields for name, description, when-to-use, content (Markdown body), source URL, allowed tools, version, and effort.

```json
{
  "Skill": {
    "ui_form": "skill",
    "category": "system",
    "fields": ["name", "description", "summary", "metadata"]
  }
}
```

Skills created this way are stored in the graph as nodes. Agent workers automatically discover linked Skill nodes and include their content in the system prompt.

### 6. Add environment variables (optional)

```bash
cp config/default/.env.example config/my-profile/.env
# Edit with your secrets
```

### 7. Add seed data (optional)

Place a `graph.json` in the profile directory. It will be used as the initial dataset when no active data exists:

```bash
cp data/examples/default.json config/my-profile/graph.json
# Edit with your seed data
```

## MCP Integration

The metadata model is automatically exposed to MCP clients (like ChatGPT). When the server starts, it builds dynamic instructions that include:

- All node types with their descriptions
- All relationship types
- The `prompt_prefix` as domain context
- The `coverage_description`, when set, with the rule to base coverage claims on it and on search results

This means MCP clients understand your custom domain concepts without additional configuration.

### Live schema changes

The profile schema comes from a schema source. The default source reads
`schema_config.json`, so a server without another source behaves as before. A
deployment that keeps its schema elsewhere passes its own source as
`RuntimeExtensions(schema_source=...)` (or calls
`config_loader.set_schema_source`): an object with `load()` returning the same
object `schema_config.json` holds. A source whose content can change also
defines `subscribe(on_change)` and awaits `on_change()` on the server's event
loop after each change; the result reports `accepted` and, when refused, an
`error_code`.

A change is refused, and the active schema, instructions and skills stay as
they were, when the new config does not validate (`invalid_schema`; unlike at
startup, a malformed node type, relationship type or capability is not dropped
but refuses the whole change), when a
stored node or edge the active schema admits would no longer be admitted
(`schema_conflicts_with_graph`, with up to 20 `conflicts`), or when the
schema-derived skill fails the skill sanitisation and limits
(`schema_rejected`). Data the active schema already refuses does not block a
change, and removing a relationship type that stored edges use is a conflict
like removing a node type that stored nodes use. Tightened relationship rules
conflict only under `relationship_rules: "block"`, and so does switching to
`block` while stored edges break a rule. An accepted change is
activated, then rebuilds the search index's type names and labels, recomputes
the MCP instructions, which clients receive on their next `initialize` or
`server/discover`, and, with MCP skills enabled, the `graph-semantics` skill;
only then does it emit a `schema.update` event to event subscriptions (see
[EVENT_SUBSCRIPTIONS.md](EVENT_SUBSCRIPTIONS.md)), so a reaction to the event
sees the new state. Changed skill files are announced with the standard
`notifications/resources/list_changed` and `notifications/resources/updated`,
and a changed tool listing with `notifications/tools/list_changed`. Applying
a schema identical to the active one changes and announces nothing, unless
a listener failed while committing the previous change (reported as
`listener_failed`): then re-applying it recomputes everything again and
sends the notifications the failed commit did not deliver. With
`RuntimeExtensions(subscription_bus=...)` the listen streams use a shared bus
backend, which carries only the standard events above, so clients connected
to other replicas receive the notifications too; each replica still needs its
source to announce the change locally. `graph://profile` changes are computed
per replica and stay off the shared bus. A
worker-only runtime (`create_worker_runtime`) follows the source too, so its
loader and search use the new schema.

### ARD discovery (`discovery_config.json`)

An instance can publish an [Agentic Resource Discovery](design/ard-discovery.md)
(ARD) manifest at `/.well-known/ard.json`, so crawlers and agent hosts can find
its MCP server. It is opt-in and configured in its own file,
`discovery_config.json`, read from the directory of the `schema_config.json`
in use: the one `SCHEMA_FILE` (or `GRAPH_SCHEMA_CONFIG`) names, else
`COMMUNITYOVERVIEW_TENANT_CONFIG_DIR`, else `config/default/`. There is no
separate fallback chain: a profile with its own `schema_config.json` but no
discovery file has discovery `off`. The file is kept apart from
`schema_config.json` so no schema or presentation text can reach the manifest.

```json
{
  "discovery": {
    "mode": "listed",
    "mcp_front": "oauth_gateway",
    "public_base_url": "https://graph.example.org",
    "publisher_domain": "graph.example.org",
    "entry": {
      "slug": "research-graph",
      "display_name": "Research knowledge graph",
      "description": "Knowledge graph of research actors, initiatives and resources.",
      "representative_queries": [
        "Which initiatives work on open research data?",
        "Find guidelines about data sharing"
      ],
      "tags": ["knowledge-graph"]
    },
    "cache_max_age_seconds": 300
  }
}
```

| Key | Default | Rule |
|---|---|---|
| `mode` | `off` | `off`: no manifest and no route. `listed`: the manifest is served without authentication and lists one MCP server entry built from this file only. `public`: that entry followed by one entry per listed skill (see *Skill entries* below), allowed only when MCP is open (see below). |
| `mcp_front` | none; required unless `off` | `direct` or `oauth_gateway`: what clients reach the MCP endpoint through. The backend cannot detect a gateway in front of it. |
| `public_base_url` | none; required unless `off` | `https://<host>[:<port>]` exactly: lower-case scheme and host, no path (not even `/`), query, fragment or user info, port 1–65535 without leading zeros. `http` only for `localhost`. The host is a DNS name of at least two labels (IDNA 2008 A-labels) or `localhost`, never an IP address. The MCP URL published is `<public_base_url>/mcp`; nothing is taken from the request's `Host` header. |
| `publisher_domain` | none; required unless `off` | Lower-case FQDN of at least two labels (IDNA 2008 A-labels, no port) or `localhost`, equal to the host of `public_base_url`; a parent domain is refused. |
| `entry.slug` | none; required unless `off` | `^[a-z0-9]+(-[a-z0-9]+)*$`, at most 63 characters. `<publisher_domain>/<slug>` is the server card `name` and must fit in 200 characters. The server identifier is `urn:air:<publisher_domain>:<slug>:mcp`. |
| `entry.display_name` | none; required | 1–100 characters of plain text. |
| `entry.description` | none; required | 1–100 characters of plain text (also the server card description). |
| `entry.representative_queries` | none; required | 2–5 items, each 1–200 characters of plain text. |
| `entry.tags` | `[]` | At most 10, each matching the slug pattern and at most 40 characters. |
| `cache_max_age_seconds` | `300` | Integer 0–86400, the `max-age` of the response. |

Unknown keys are refused at every level. Plain text means: no leading or
trailing whitespace; only letters, numbers, punctuation, symbols, combining
marks (Mn, Mc) and U+0020 SPACE; no Unicode default-ignorable characters, no
`<` or `>`, nothing matching the skills loader's prompt-injection patterns
(`backend/skills/loader.py`). No entry text, tags included, may name an
`urn:air:` identifier (in any ASCII case, also after NFKC normalisation)
outside `urn:air:<publisher_domain>:<slug>:`. Text that fails is refused, never
cleaned.

**Validation matrix.** Each flag is on only when set to `true` (any case);
any other value counts as false. MCP is *open by configuration* when
`MCP_AUTH_ENABLED` is set to anything but `true` (so `MCP_AUTH_ENABLED=1` opens
it), or when `AUTH_ENABLED` and `MCP_BASIC_AUTH` are both false. The check reads
these flags, not whether credentials are set, so `AUTH_ENABLED=true` without a
password still counts as protected. In the table, *false* for
`MCP_AUTH_ENABLED` means set to any value other than `true`.

| `AUTH_ENABLED` | `MCP_BASIC_AUTH` | `MCP_AUTH_ENABLED` | `mcp_front` | MCP open | `public` | `listed` |
|---|---|---|---|---|---|---|
| false | false | unset / true / false | `direct` | yes | allowed | allowed, warning |
| true | any | unset / true | `direct` | no | **refused** | allowed |
| true | any | false | `direct` | yes | allowed | allowed, warning |
| false | true | unset / true | `direct` | no | **refused** | allowed |
| false | true | false | `direct` | yes | allowed | allowed, warning |
| any | any | any | `oauth_gateway` | no (gateway) | **refused** | allowed |

`TRUST_FRONT_LAYER_ACTOR=true` also refuses `public`, and suppresses the
`listed` warning. *Refused* means the app does not start: `create_app` raises a
configuration error naming the rule, and never falls back to another mode. The
same happens for an unreadable or non-JSON file, any invalid key or value (the
error names the fields, never their values) and a built manifest that does not
validate against the pinned ARD entry and server card schemas in
`backend/config/discovery_schemas/`. *Allowed, warning* logs a startup warning
that `public` would describe the open server more fully.

**Skill entries.** In `public` with MCP skills enabled, the manifest lists, in
catalogue order, `graph-working-method` and `graph-semantics` (with fixed text,
no schema names) and each Skill node with `metadata.discoverable: true` (the
JSON boolean; `create_skill` takes `discoverable`, default `false`). A skill is
listed only when the MCP skill read check allows a caller with no identity, so
the flag never grants access: a node hidden by graph narrowing or a denying
authorization hook stays out. The entry's `identifier` is
`urn:air:<publisher_domain>:<slug>:skill.<skill-name>`, `url` its
`skill://…/SKILL.md` resource, `metadata.mcpServer` the server identifier and
`metadata.sha256` the hex digest of the served `SKILL.md`. A Skill node's
`displayName` and `description` are its name and `when_to_use` after skill
sanitisation, whitespace runs folded to one space; a node whose text then fails
the plain-text rules above (or exceeds 100 and 1024 characters) is left out, and
every entry must pass the checks applied to `DiscoveryProvider` output or it is
dropped whole. `listed` never lists skills, whatever the flag.

The discovery file is read once at startup; edit it and restart to change it.
The manifest is served from memory. In `public` it is rebuilt, at most once a
second, after a Skill node is created, updated (the flag included), archived
or deleted, after a schema change and after the skills catalogue changes, so
listings appear and disappear without a restart (a new Skill node is listed
once the catalogue serves it, which follows Skill node changes on its own); a rebuild that fails
validation keeps the previous manifest served and is retried. Each entry's `updatedAt` is when
its content last changed: after a restart, the discovery file's modification
time for the server entry, the core skill module's for `graph-working-method`,
the schema file's for `graph-semantics` (a custom schema source supplies its own through `modified_at()`, or the entry has none) and the node's `updated_at` for a Skill
node; a rebuild keeps an unchanged entry's value and gives a changed one the
time of the change. `Last-Modified` is the latest of them, so a restart with
unchanged sources keeps the same ETag. The endpoint is described in
[backend/DEVELOPMENT.md](../backend/DEVELOPMENT.md#authentication-and-the-unauthenticated-read-surface);
deployment, including behind the OAuth gateway, in the
[deployment guide](DEPLOYMENT_GUIDE.md#ard-discovery-manifest).

## Example: SCB Profile

The `config/scb/` profile demonstrates a domain-specific configuration for Statistics Sweden (SCB). It adds node types like:

- **Dataset** — Statistical datasets
- **Hållpunkt** — Stable data product commitments
- **Undersökning** — Statistical surveys
- **Variabel** — Statistical variables
- **Värdemängd** — Value sets / code lists
- **Population** — Target populations
- **Klassifikation** — Statistical classifications (SNI, SSYK, etc.)

These are in addition to the common types (Actor, Initiative, Resource, etc.) that are shared across profiles.

## Example: stat-metadata Profile

The `config/stat-metadata/` profile models European Statistical System metadata.
Its metamodel covers the MetaPlus concepts while deliberately keeping the number
of node types small:

- **DataSet** — statistical datasets. Register structure is expressed with the
  subtypes `Register`, `RegisterVariant` and `RegisterVersion` rather than with
  separate node types.
- **Variable** — statistical variables. Subtypes carry both the conceptual level
  (`RepresentedVariable`, `InstanceVariable`) and the semantic role (`Identifier`,
  `Measure`, `Attribute`), and one node may hold several. Column-level details
  (`column_name`, `data_type`, `length`, `format`) are attributes on the variable;
  there is no separate Column node type.
- **Population** — the set of units a dataset or register version describes.
  Version-specific timing is carried on the `HAS_POPULATION` edge.
- **ValueDomain** — permissible values, with the subtypes `EnumeratedValueDomain`,
  `NumericRangeValueDomain` and `DescribedValueDomain`.
- **CodeList** — simple, normally flat value lists. Structured entries live under
  the metadata key `codes` as `[{code, label}, …]`.
- **Classification** / **ClassificationItem** — formal, managed and often
  hierarchical classifications (NACE, NUTS, COICOP) and their codes. The hierarchy
  is expressed with `HAS_CHILD_ITEM` between items rather than with level nodes.

`Variable` replaced `InstanceVariable` as the primary node type. Existing data is
migrated with `scripts/migrate_stat_metadata_metaplus.py`, which converts each
`InstanceVariable` node to `Variable` while adding `InstanceVariable` as a subtype,
so nothing about a variable's meaning is lost. `InstanceVariable` remains a valid
subtype; it is no longer a primary type.

A `CodeList` becomes a `Classification` only when it explicitly says it is one —
`metadata.is_classification`, or the `Statistical Classification` subtype. A node
whose name merely looks like a classification is left alone and reported. This
profile's data is demonstration data, and some of its nodes were stubs, so
`demo_enrichment.json` supplies the metadata they were missing before that rule
runs (`--enrich`). Keeping enrichment in its own reviewable file means the
conversion rule stays strict and every node that passes only because of an
enrichment is visible in one place.

The profile's `graph.json` is example data only. Runtime state — `EventSubscription`, `Agent` and `Skill` nodes, as well as
legacy `SavedView` and `VisualizationView` nodes — does not belong in it. A seed captured by
exporting a live instance carries that state along, so run
`scripts/strip_profile_runtime_nodes.py` over any such export before committing it:
it removes those node types and every edge touching them, drops the file's
`metadata.journal_id`, and refuses to write if the result would leave a dangling
edge. Watch for what rides along in them — `EventSubscription` nodes carry webhook
URLs, which is how a personal lab hostname once reached this repository. The
`journal_id` is the lineage the graph journal beside a running instance's
`graph.json` belongs to (see `DATA_MANAGEMENT.md`, *Graph Journal*); an export
through the app never carries it, but a `graph.json` copied by hand does, and a
seed that keeps it gives every instance seeded from it the same lineage. A test
(`backend/tests/test_strip_profile_runtime_nodes.py`) fails if a committed seed
carries the key.

Metadata keys on `Variable` are snake_case, matching the convention every other
profile follows. Metadata keys on `DataSet`, `DataStructure` and
`StatisticalProgramme` are snake_case and declared in the profile fields. A `Variable` node's
semantic role is carried by its subtypes (`Identifier`, `Measure`, `Attribute`):
no node carries a `role` metadata key, and a `DataStructure` lists its variables
through `HAS_VARIABLE` edges rather than a `roles` metadata map. Neither key is
declared as a node field, since that would give the UI a second, separately
editable copy of the subtype that can drift out of agreement with it. Edge
metadata is outside this rule; one seed `HAS_VARIABLE` edge still records a
`role` value of its own.

Two values are documented rather than schema-validated in this step:

```text
sensitive_personal_data_status: confirmed | not_confirmed | context_dependent | unknown
identity_status:                confirmed | not_confirmed | potential | unknown
```

## Example: project-orchestrator Profile

The `config/project-orchestrator/` profile is a guided profile for planning and
steering a multi-workstream project. It is laid out as a reviewable package:
`profile-package.json` lists every file with its SHA-256 digest and role, and
`README.md` in the profile is the operator guide (compatibility, permissions,
install steps and what each changes, validation, removal and recovery).

- **Types:** `Project`, `Workstream`, `Task` (`duration_days`, `status`,
  `percent_complete`), `Milestone`, `Deliverable`, `Decision`, `Risk`, `Issue`,
  `Team`, `Stakeholder` and `StatusUpdate`. Owners are teams or roles, not people.
- **Dependencies:** `DEPENDS_ON` is finish-to-start between tasks, milestones and
  deliverables; durations are calendar days. The prompt prefix carries the
  critical-path, slip and status-update procedures for the interactive
  assistant; the three `SKILL.md` files hold them in full for agent runs, the
  only path that loads `skills_dir`. The profile's `skills_dir` replaces the
  default one, so Impact Analysis is not loaded with it.
- **Views:** two read-only profile templates under `templates/` (see
  [TEMPLATES_CONTRACT.md](TEMPLATES_CONTRACT.md)). Insert them with
  `mode: "reference"` to show the seed's own nodes; the default copy insertion
  creates new graph nodes without scheduling data (template snapshots carry
  only `color`/`icon` metadata), so the critical-path, slip and status
  procedures apply to the seed's nodes, not to copies.
- **Agents:** two `agent_modes.built_in` definitions, `dependency-checker`
  (event-triggered) and `status-digest` (scheduled). They run only once an
  operator creates an Agent node for them and gives it a trigger (event
  subscription filters, or `metadata.schedule` with a scheduler); the guide
  recommends `autonomy_level: propose`.
- **Seed:** `graph.json` is a fictional example project in four workstreams. It
  is copied only on a first start with no active graph, like any profile seed.

`backend/tests/test_project_orchestrator_profile.py` checks that the schema,
agents and skills load, the seed matches the schema's field and relationship
rules and carries no runtime state, the views are valid templates of seed nodes,
the inventory digests match, and the worked scenario in `WALKTHROUGH.md` (the
critical path to go-live and two slips) holds for the seed.

## Example: demo Profile

The `config/demo/` profile is the recurring example graph for screenshots,
recordings and walkthroughs. Start it with `./start-dev.sh --profile demo`.
Every organisation, place and person in it is invented.

- **Types:** the default profile's ten domain types (Actor, Initiative,
  Capability, Resource, Legislation, Theme, Goal, Event, Data, Risk) in the
  demo profile's own colours, plus three relationship types: `USES`
  (initiative or actor uses data, a resource or a capability), `THREATENS`
  (risk threatens a goal, initiative or capability) and `MITIGATES`
  (initiative or capability reduces a risk).
- **Seed:** `graph.json` is a single-organisation asset and risk register for
  a fictional nature trust. It covers shoreline sites, equipment, data,
  stewardship measures, dependencies and risks. It uses every domain node
  type and every relationship type except `USES_SKILL`, and holds one
  `ActiveKnowledgeCollection` (Beach survey, short name `beach-survey`) with
  one `CollectionResponse`. Like any profile seed it is copied only on a first
  start with no active graph.
- **Session layer:** a seed cannot carry a staged session, since session layers
  are stored beside the graph rather than in it. `session_layer.json` holds the
  example instead: two new nodes with their edges, in the `add_nodes` shape,
  and one change to an existing node's description, in the `update_node`
  shape. Create a session with `write_mode` `staged` and send these writes with
  its session id (REST or MCP); they stay in the session's layer, and the main
  graph is unchanged until they are merged. The file is not read at startup.

`backend/tests/test_demo_profile.py` checks that the seed loads and validates
against the profile's schema, covers every node type, carries no runtime state,
and that the session-layer example stages on top of it without changing the
graph.

## System Node Types

The loader injects these node types from code (`SYSTEM_NODE_TYPES` in `backend/config/config_loader.py`) on every load, regardless of profile:

- **SavedView** — Legacy graph data type, retained for compatibility
- **VisualizationView** — Legacy graph data type, retained for compatibility
- **EventSubscription** — Webhook subscription for graph mutation events
- **Agent** — AI agent configuration
- **Skill** — Reusable AI skill definition
- **ActiveKnowledgeCollection** — Structured data-gathering collection configuration
- **CollectionResponse** — A single submission gathered by an ActiveKnowledgeCollection

Do not declare these in a profile's `schema_config.json`: a profile's own declaration of a system type is removed at load time (with a warning) and replaced by the code-managed definition, so it has no effect.

To omit a system type from a profile, list its name in `system.disabled_node_types`, for example `"system": {"disabled_node_types": ["Skill"]}`. Names not in the list above are logged as unrecognised and ignored.

## Toolbar Layout

The left-side toolbar in the UI is driven by the schema:

- **Domain types** appear first (in schema definition order)
- **System types** (Agent, EventSubscription, Group) appear after a separator

The toolbar uses a two-column grid layout to accommodate many node types.

### Profile templates

Place individual v1 template JSON documents in `config/<profile>/templates/` alongside the active schema configuration. Valid documents load at startup and appear as read-only templates; invalid documents are logged and skipped. IDs already used by another profile or stored template or session (including deleted records) prevent startup; resolve the ID collision before restarting. See [Templates contract](TEMPLATES_CONTRACT.md) for the document format.


### MCP graph content profile

The `describe_graph` tool and read-only `graph://profile` resource return the
same deterministic statistics for the local graph. Each read recomputes the
profile; there is no cache or TTL. The caller's graph read access filters nodes
and both endpoints of edges, and archived nodes and edges are excluded. In a
staged session the profile is computed from the session's composed view, like
other composing reads.

`node_count` is the visible total. `node_types` and `subtypes` contain counts;
`tags` counts nodes carrying each tag. `relationships` reports each directed
source type, relationship type and target type, the number of distinct source
nodes with at least one matching edge, and that count divided by the visible
source-type count. `central_nodes` ranks nodes by visible incident edge count,
including zero-degree nodes, with ties ordered by ID. Each list is capped at 100
entries. Each string is truncated to 256 Unicode characters in the response;
ordering and counts use the original values, so truncated labels can coincide.
Types, subtypes and relationships are ordered by name; tags are ordered
by descending count then name. A self-loop contributes two to degree.
When `presentation.coverage_description` is set, `describe_graph` and the
resource also return it as `coverage_description`.

When MCP skills are enabled, each listen stream compares its own authorized
profile, evaluated with the listen request's own authorization headers,
and receives the standard
`notifications/resources/updated` for `graph://profile` only when that profile
differs from its baseline or the one at its last notification. The baseline is
taken in the background right after the stream subscribes, or within one
debounce window (250 ms) if a comparison is already pending; a change landing
before it is part of the baseline. Comparisons run at most once per debounce
window, from one snapshot of the graph shared by every stream, and once per
distinct access scope; the storage write lock is held only while the snapshot's
plain fields are copied.
Graph changes, whole-graph imports and reloads (including an external change applied as
a reload) all trigger the comparison. While its read access is denied nothing
is sent, and access returning to an unchanged profile announces nothing. A stream that has never been able to read the profile is notified on
the first graph change after access is granted. The comparison uses the main
graph, not a staged session's composed view: staged session writes send no
notification, and a main-graph change masked by a session layer still sends
one. Notifying from a session's composed view is not yet implemented. The
notification carries no profile content. With skills disabled the
bus is absent and no notification is published. Graph content does
not change skill files or their digests.

### Node type conventions digest

The read-only MCP tool `get_type_conventions(node_type?)` and
`GET /api/meta/type-conventions?node_type=` return, per node type, a generated
digest of the type's conventions. Both the in-app chat prompt and the MCP
instructions tell the assistant to check it before creating or linking nodes;
the digest itself is never inlined into a prompt. Each entry of `node_types` has:

- `schema`: the type's `description` and `fields`, and the relationships its
  applicability allows: `outgoing` (with `target_types`) and `incoming` (with
  `source_types`). An empty rule list or `*` allows any type and is shown as
  `["*"]`.
- `usage`, over the nodes and edges the caller can see (as `describe_graph`:
  archived entities and edges with a hidden endpoint are left out):
  `node_count`; `subtypes` with counts, each with its own `name_patterns`;
  `name_patterns` with count, share and one example (`acronym_dash_name` for
  "SCB - Statistics Sweden", `name_paren_acronym`, `acronym_only`,
  `name_dash_qualifier`, `plain`); `field_completeness`, the share of nodes
  with a value in each schema field (a field no node fills is absent);
  `relationships`, the share of nodes with at least one edge of each direction,
  relationship type and other type; and `pairs`, per (source type, target type)
  the edge count and the top relationship types and edge labels with shares.
  Lists are capped and strings truncated as in the graph content profile.
- `authored`, only when the type has authored conventions (below): its
  non-empty rule lists, as written in the profile.
- `hints`: at most four suggestions, each with `kind` (`relationship`,
  `subtypes` or `name_pattern`), a `key` and `source: "generated"`. A
  relationship or naming hint needs at least 30% of the type's nodes, and at
  least two. Authored rules win on conflict: authored `naming` drops the
  `name_pattern` hint and authored `preferred_relationships` the
  `relationship` hints. The web app's create-node dialog lists the authored
  rules first, then the hints, at most six lines in all.

#### Authored conventions

A node type may carry optional rules written by the profile's author, which
assistants and the create-node dialog put before the generated patterns:

```json
"Actor": {
  "description": "Organisations and agencies",
  "conventions": {
    "preferred_relationships": ["Link an actor to the initiatives it leads with BELONGS_TO"],
    "quality": ["Write the description in one or two sentences"],
    "naming": ["Acronym, a dash, then the full name: 'SCB - Statistics Sweden'"],
    "avoid": ["Personal names; model people as contacts, not actors"]
  }
}
```

All four lists are optional. Each holds at most 10 non-empty strings of at
most 300 characters (surrounding whitespace is trimmed), and no other key is
accepted. At startup an invalid `conventions` block is logged and ignored and
the type is kept; a live profile change with one is refused. `GET /api/schema`
includes `conventions` only for types that have rules; without any, the
schema, the digest and the generated graph-semantics skill are unchanged.

Results are cached per access scope, dropped on every graph write or reload and
after 60 seconds (which also covers another instance's writes). A staged
session's composed view is computed per read, uncached.
