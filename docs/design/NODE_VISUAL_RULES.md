# Node visual rules: proposed contract

This design is for review; no rule configuration or rendering described here is
implemented by this document. It extends [configurable node shapes](NODE_SHAPES.md)
without changing graph data. The aim is to let a profile map node types to
shapes and attach small semantic stickers based on tags or declared attributes,
while preserving interaction state and existing sessions.

## Scope and configuration

Use the existing root `node_shapes` library and `schema.node_types.<type>.shape`
for type-to-shape mappings. Definitions, their names, and complete-selection
resolution remain as specified in NODE_SHAPES.md. Add an optional root
`node_visual_rules` object in the same profile `schema_config.json`, with the
[JSON Schema sketch](node-visual-rules.schema.json) applying to that object.
Profile file fallback is whole-file, as in [PROFILES.md](../PROFILES.md); rules
are not merged with the default profile. Rules are presentation configuration,
not node metadata, a query language, or an authorization mechanism. The server
must validate and expose the sanitized config through the schema path; clients
must not infer permissions from the appearance of a node.

Example fragment (the `standard` shape is defined in `node_shapes`):

```json
{
  "schema": {"node_types": {"Risk": {"shape": "standard"}}},
  "node_visual_rules": {
    "version": 1,
    "rules": [
      {"id": "urgent", "priority": 90, "when": {"types": ["Risk"], "all": [{"tag": "urgent"}]}, "sticker": "alert"},
      {"id": "high-risk", "priority": 80, "when": {"types": ["Risk"], "all": [{"field": "risk_level", "equals": "high"}]}, "sticker": "warning"}
    ]
  }
}
```

A rule matches when its optional `types` contains the exact node type and every
predicate in `all` matches. Without `types` it applies to all types. Tags are
exact, case-sensitive strings in the node's tags array. Attribute equality is
exact and type-sensitive for JSON string, number or boolean values; missing,
null, arrays and objects do not match. Only `type`, `name`, `summary` and
scalar fields declared by the applicable type are eligible, using the existing
shape binding lookup (metadata first, then top-level fallback). No dotted paths,
coercion, expressions, regexes, HTML or arbitrary metadata access are allowed.
Rules do not modify nodes. For a rule without `types`, eligibility is checked
against each node's type at evaluation time.

## Resolution and precedence

Resolve once per node from low to high precedence, with independent channels:

1. Start with the existing built-in card and graph theme tokens for surface,
   text and state colours. The theme supplies defaults, not semantic facts.
2. Apply the profile's type shape selection and existing type colour resolution
   (`presentation.colors` before the declared type colour). A shape is a whole
   selection, never a field-wise merge.
3. Evaluate all matching profile rules and select stickers as described below.
   Stickers add meaning; they do not replace the shape, colour or state.
4. Apply session type shape selection, then per-node shape selection. An
   explicit built-in selection stops inheritance. Missing or invalid selected
   references resolve directly to the built-in card, as in NODE_SHAPES.md.
   Session shape choices do not suppress rule stickers. This proposal adds no
   session rule editor or session sticker overrides.
5. Compose interaction states last: staged, marked, pulse, dimmed, selected and
   remote selection retain their existing semantic cues and accessible names.
   Selection and focus indicators must remain visible over shape and stickers;
   dimming must not erase them. State does not change the resolved shape or
   rule matches. Reduced motion and accessibility constraints apply last even
   to a session selection or theme.

This is channel precedence, not an instruction to paint one opaque layer over
another. State cues have reserved space or an outline, and stickers must not
hide text, actions, handles or one another. The resolver should be a pure,
side-effect-free function, like `resolveEdgeVisuals`, returning a normalized
shape selection, ordered sticker identifiers and diagnostics; state styling
remains a separate final composition, as edge opacity is composed separately.
No rule may override a state cue.

For example, a Risk with `urgent` and `risk_level: high` matches both rules
above. Its profile selects `standard`; a session node override selecting a
triangle wins for shape. Both alert and warning stickers remain, in priority
order, and selection is still visible. If the triangle reference is missing,
the built-in card is used, not `standard`; the stickers and selection remain.
A Risk with only `risk_level: high` gets the warning sticker. A different type
with the same attribute gets neither rule because both restrict `types`.

## Stickers and multiple matches

The proposed initial built-in registry has `alert`, `warning`, `info` and
`check`, each a fixed vector glyph and localized semantic label, rendered using
semantic foreground/background tokens. These identifiers are stable; artwork,
labels and theme-specific colours belong to the client registry, not profile
JSON. No remote URL, user-supplied SVG, emoji font or arbitrary CSS is accepted.
The labels describe the sticker (for example, “Warning”); the node's own data
remains available to explain why it matched. The registry must be available to
canvas and export renderers from the same source.

Sort matching rules by descending integer priority, then ascending ASCII rule ID.
Deduplicate by sticker ID after sorting, keeping the first occurrence. Display
at most three distinct stickers, in that order; expose all distinct matches in
the accessible description and a keyboard-accessible detail/overflow control.
The control must not imply that hidden stickers were absent. This cap is a
proposed default subject to owner review. Rule order in JSON has no effect.

## Accessibility, motion and geometry

Never convey meaning by colour alone: each sticker has a distinct glyph and
localized text in the node's accessible description, deduplicated in displayed
order followed by overflow. Preserve the existing type, name, mapped fields and
state announcements. Decorative duplicate glyphs are hidden from assistive
technology. Ensure keyboard access to overflow and visible focus, adequate
contrast in light, dark and high-contrast modes, and a minimum 24px screen-space
interaction target for controls. Contrast is checked against the actual adjacent
surface; use an opaque backing or a theme-safe fallback when necessary. Do not
make the sticker itself a separate focus stop unless it has an action.

Respect `prefers-reduced-motion`: retain static pulse/state cues but disable
pulsing, transitions and sticker animation. No sticker needs motion to convey
meaning. User or session choices cannot force motion when this preference is set.

The existing shape geometry descriptor remains the single source for body hit
tests, layout and centre-ray edge anchors and outward normals. Stickers and
state outlines are outside the anchor body and never move anchors. Place stickers
in a reserved region without obscuring body text or controls; include any
outside-body extent in visual bounds and collision/layout spacing, but not body
hit tests or edge intersections. On a shape or size change, preserve the centre,
refresh React Flow internals and recompute edges. Coincident centres use the
existing finite fallback. This applies equally to legacy cards and triangles.

## Export, validation and compatibility

Graph data export/import must preserve tags and attributes as data; rule config
travels with its profile, not silently inside graph nodes. Session and template
shape selections keep their existing contracts. A visual image/vector export
must render the same resolved static shape, visible stickers and state as the
canvas at capture time, including overflow indication, without external assets;
accessible text must survive where the format supports it. A data-only export
need not encode pixels. Importing data without the profile renders with the
receiving profile, so identical appearance is not promised. Unknown future
rule versions must not be interpreted as version 1.

The schema sketch checks structure, bounds and closed objects. Semantic
validation additionally requires unique rule IDs, known sticker IDs, known
explicit types and fields eligible for each explicit type. Invalid entries or
references must yield a diagnostic identifying the rule and be isolated on
startup; valid rules and the graph still load. Before filtering invalid entries,
group every object entry whose `id` is a valid schema name by its exact,
case-sensitive ID. If an ID occurs more than once, isolate every entry in that
group, even if some have other validation errors or are identical. Report a
collision diagnostic for each entry, identifying its ID and original array index;
entries without a valid ID receive their own validation diagnostics. For
example, two `urgent` rules selecting `alert` and `warning` both get isolated,
while a uniquely named valid rule still loads, regardless of array order or
priority. The same applies if one `urgent` entry has an unknown sticker. A
malformed or unsupported root
version disables the entire ruleset with a diagnostic. For live config writes,
reject the candidate atomically instead of silently dropping entries, consistent
with the current loader's candidate path. Validation must occur server-side and
again defensively at the client boundary; size limits apply before evaluation.
The loader models, schema transport and client must be extended together in a
future implementation. The sketch is not wired into current validation.

With the section absent or empty, existing cards, configured shapes, colours,
states, geometry and exports remain unchanged. Unknown stickers or malformed
rules cannot break rendering. An older client that does not understand rules
continues to show its existing shape and state without stickers; it must not
rewrite or discard rule configuration. Rules are visual hints, so missing them
must never hide data or change permissions.

## Questions for owner review

- Is a maximum of three visible stickers and an accessible overflow control the
  right density for the canvas?
- Are the four proposed sticker meanings and their fixed registry sufficient,
  or should a later library allow operator-defined semantics and artwork?
- Should session participants eventually be able to override or suppress
  stickers, and if so should that choice be shared and exported with a session?
- Should image exports include transient selection and remote-presence cues by
  default, or offer an explicit clean-export option?
