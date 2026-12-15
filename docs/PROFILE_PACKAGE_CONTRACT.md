# Guided profile package contract v1

**Draft for owner approval.** This contract specifies a portable delivery and
pilot review format; it does not describe an implemented package loader or
marketplace. A guided profile brings together a domain model and guidance for
using it. It is separate from a configuration profile, a graph, a session, and
an individual [template](TEMPLATES_CONTRACT.md).

## Package and version

A package is a reviewed directory of files, distributed as a unit. Its root
contains `profile-package.json`, with the following required fields. This is a
human and operator contract for v1; the application does not read the manifest.
Paths are relative to the package root, use `/`, and must resolve to regular
files inside that root. No absolute paths, `..`, symlinks, or remote executable
content are permitted. Every supplied file, including documentation, is listed
once in `files` with its SHA-256 digest; the manifest itself is excluded. The
operator verifies the inventory and digests before use. A digest identifies
bytes, not a trusted publisher: obtain the package and expected manifest through
a trusted channel and review their provenance.

| Field | v1 requirement |
| --- | --- |
| `contract_version` | Integer `1`. Unknown versions are not installed. |
| `id`, `version` | Stable, nonempty publisher-qualified identifier and immutable release version. A changed release gets a new version; never reuse an id/version for different bytes. |
| `name`, `description` | Human-readable purpose and intended audience. |
| `publisher`, `license`, `source`, `published_at` | Publisher, license or usage terms, source and release date sufficient to trace and review the release. Identify third-party sources and rights in the documentation. |
| `compatibility` | Tested application release or revision, required configuration and dependencies, supported deployment/storage assumptions, and known limitations. State how an operator verifies them; untested combinations are not claimed compatible. |
| `files` | Array of `{path, sha256, role}` entries for every supplied file. Roles are `schema`, `seed`, `skill`, `agent`, `view`, `prompt`, or `documentation`. |
| `permissions` | Declared graph reads/writes, tools, integrations, credentials references, network access and agent triggers needed by each applicable component, including optional ones. State `none` where applicable. |
| `install` | Instructions path and a list of components to enable, prerequisites, target assumptions, and whether each step changes configuration, a session, or graph data. |

The manifest describes what is present; it does not grant authority, execute
instructions, or imply that a component is supported by a loader. A package
must include a schema and operator/user documentation. Other roles may be
absent, but the documentation must explicitly say which are absent and why.
The documentation identifies the intended outcome, example workflow, setup,
validation, limitations, disable/removal and recovery steps. No secrets,
customer data, runtime journals, operational state or private deployment
identifiers belong in a package. Credential references are names only; supply
secrets separately through the deployment's normal secret management.

## Components and current delivery

| Role | Contents and delivery today |
| --- | --- |
| Schema | A `schema_config.json` in `config/<profile>/` defines node and relationship types, presentation and supported agent mode configuration. Profile fallback and schema rules are in [PROFILES.md](PROFILES.md). Document dependencies on defaults and any schema changes that conflict with existing data. |
| Seed | Optional `graph.json` is example starter data, not a migration or a live link. Validate nodes, edge endpoints and types against the packaged schema; identify example records and dependencies. Strip runtime nodes and metadata from exports as described in [PROFILES.md](PROFILES.md). |
| Skill | `skills/<name>/SKILL.md` files and their supporting files follow the existing skill format and loader configuration. List tools and behavioral instructions for review; default skills also load. |
| Agent | Agent mode definitions use the existing schema configuration; any Agent or Skill nodes in seed data are graph data. Document their prompts, linked skills, triggers, capabilities and credential references. Inclusion does not enable execution or grant capabilities. |
| View | Describe whether a view is a seed graph SavedView, a session artifact, or a read-only profile template. State its dependencies and how to load it. Profile templates are individual v1 documents in `config/<profile>/templates/`; their validation, collision and insertion rules are in [TEMPLATES_CONTRACT.md](TEMPLATES_CONTRACT.md). A template is not itself a saved view. |
| Prompt | Identify prompt prefix/suffix in the schema and prompts in skills or agent definitions; review them as instructions, not authority to bypass permissions or confirmation. Standalone prompt files require an operator to place their contents in a supported field. |
| Documentation | Include a user walkthrough and operator instructions with compatibility, provenance, permissions, validation and recovery evidence. |

Curated files can be delivered now and placed by an operator using the existing
profile and template mechanisms. An operator can assist with an explicitly
approved import using existing interfaces, subject to their permissions. A
package manifest, discovery, dependency resolution, automated validation or
installation, signatures, distribution, updates, revocation and marketplace
catalog are not implemented by this contract. Do not represent them as available.

## Installation and customer confirmation

1. The operator obtains the release from a trusted source, checks its inventory,
   digests, provenance, license and compatibility, and reviews every component,
   instruction, permission, integration and trigger. Reject missing, unexpected,
   modified or incompatible content; do not partially install it silently.
2. Identify the exact target, its active data and schema, required access, and
   the proposed changes. Test in an isolated environment first. Present the
   customer with the package id/version, source, components, requested permissions,
   target, expected effects, risks and recovery plan. Obtain and record an
   authorized customer's explicit confirmation for those effects before applying
   them. A package selection or a prompt is not confirmation of graph writes.
3. Place reviewed configuration and files through the deployment's existing
   profile process. With `start-dev.sh`, a profile seed is copied only when no
   active graph exists and no explicit data source is provided; existing active
   data is retained. `--data` explicitly overwrites the active file: never use
   it against a customer graph as a side effect of profile selection. Other
   storage and launch paths must be checked independently; see
   [DATA_MANAGEMENT.md](DATA_MANAGEMENT.md).
4. Check schema compatibility before activation. Live schema changes follow the
   existing validation and conflict boundary in [PROFILES.md](PROFILES.md#live-schema-changes);
   selecting a profile does not authorize a data migration. To add or replace
   data in an existing graph, separately present the exact import or insertion,
   its scope and consequences, obtain explicit authorization, use the existing
   access-controlled operation, and verify its result. Template copy insertion
   can create graph nodes; reference insertion changes a session and refers to
   existing nodes. Follow the template contract and staged-merge rules.
5. Verify the active profile and expected components, record the result and
   any deviations, and enable only approved agents and integrations with their
   separately configured permissions. If a step fails, stop and use the
   documented recovery procedure; report any partial effects. Preserve a tested
   backup appropriate to the target before an authorized destructive change.

Removing configuration or disabling agents does not undo imported graph data.
For an upgrade, compare the installed and proposed versions, permissions,
schema and data effects; repeat compatibility review and customer confirmation.
Rollback must identify the prior configuration and any separately authorized
restoration of data. Do not automatically delete or overwrite customer edits.

## Pilot acceptance

Apply the following gates independently to **each of the four selected pilot
profiles**. A profile is accepted only when its evidence identifies its exact
package id/version and reviewer; an aggregate demonstration does not substitute
for four results. Selection and approval of the four profiles remain with the
owner. Record evidence outside the package in the appropriate review record,
without publishing customer data.

- **Completeness and provenance:** inventory and digests match; source, rights,
  versions, component omissions and documentation are reviewed. The walkthrough
  demonstrates a meaningful domain outcome with the supplied example data.
- **Compatibility and behavior:** record the application revision, environment
  and dependencies tested. Load the schema and skills, validate seed references,
  and exercise each included view, prompt and agent definition using the stated
  prerequisites; record results and limitations. Agent execution and external
  connections require explicit approval and appropriate test credentials.
- **Boundary and recovery:** demonstrate an isolated first start with the seed,
  and a start with existing active data preserved. Show any proposed existing
  graph import or template insertion as a separately authorized operation;
  verify backup and recovery instructions in an isolated target. Record effects
  and any failure or partial-effect handling.
- **Governance and usability:** review minimum permissions, triggers and
  provenance; verify no secrets or customer data ship. A representative user
  can follow the walkthrough, understand example versus customer data, and
  confirm the proposed effects. Record reviewer/customer confirmation, outcome,
  unresolved limitations and owner acceptance before pilot use.

These are acceptance criteria for a curated pilot, not a claim that the four
packages exist or that the marketplace is available.
