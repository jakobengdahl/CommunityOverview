// Pure transforms between the server-side annotation model and the
// canvas-facing shapes GraphCanvas emits/consumes. Shared by the shared-session
// lifecycle (useSharedSession) and by App's incremental-op and snapshot paths.
import { createAnnotation, normalizeAnnotationDocument } from '@community-graph/ui-graph-canvas';

// Group boxes persist inside the generic server-side annotation list as
// `kind: "group"` (design 3.1). These two helpers translate between that
// server shape and the {groups, parentIds} shape the canvas round-trips.
// An annotation this version cannot read is dropped, not fatal. It used to
// take the whole call down, which in the app means the session never opens —
// the user losing everything because one stored decoration had a kind that no
// longer exists. Reported to the console so the discard is findable, since a
// silent drop looks to the user like their annotation was deleted.
function skippedAnnotation(annotation, error) {
  console.warn('Skipping an annotation this version cannot read:', annotation, error?.message);
}

function skippedOverlay(overlay, error) {
  console.warn('Skipping an annotation overlay that cannot be saved:', overlay, error?.message);
}

function documentAnnotations(annotations) {
  if (annotations == null) return [];
  if (annotations?.schema_version === 1 && Array.isArray(annotations.annotations)) {
    return normalizeAnnotationDocument(annotations, { onSkipped: skippedAnnotation }).annotations;
  }
  if (Array.isArray(annotations)) {
    return normalizeAnnotationDocument(annotations, { onSkipped: skippedAnnotation }).annotations;
  }
  // Still fatal, deliberately: a payload whose annotation slot is not a list at
  // all is a malformed session, not an annotation this version cannot read.
  throw new Error('Malformed session payload: state.annotations is not an array');
}

export function annotationDocumentToLegacyMetadata(documentInput) {
  const document = normalizeAnnotationDocument(documentInput || [], {
    onSkipped: skippedAnnotation,
  });
  return {
    annotation_schema_version: document.schema_version,
    annotations: annotationsToOverlays(document),
    groups: annotationsToGroups(document).groups,
  };
}

export function savedViewMetadataToCanvasMetadata(metadata = {}) {
  const document = legacyMetadataToAnnotationDocument(metadata);
  const { groups, parentIds } = annotationsToGroups(document);
  return {
    groups,
    parentIds,
    annotations: annotationsToOverlays(document),
  };
}

// A SavedView node's layout as a session replace carries it (see
// SessionSyncClient.sendMembership); the canvas's clear left nothing hidden.
export function savedViewLayout(metadata = {}) {
  return {
    positions: metadata.positions || {},
    hidden_node_ids: [],
    annotations: legacyMetadataToAnnotationDocument(metadata).annotations,
  };
}

export function legacyMetadataToAnnotationDocument(metadata = {}) {
  const skip = { onSkipped: skippedAnnotation };
  if (metadata.annotation_document)
    return normalizeAnnotationDocument(metadata.annotation_document, skip);
  if (metadata.annotations != null && !Array.isArray(metadata.annotations)) {
    throw new Error('Malformed session payload: state.annotations is not an array');
  }
  if (metadata.annotation_schema_version === 1 && Array.isArray(metadata.annotations)) {
    return normalizeAnnotationDocument(metadata.annotations, skip);
  }
  // Groups and overlays now both apply the same "skip the unreadable entry,
  // keep the rest" rule before handing the composed document to the normalizer.
  return normalizeAnnotationDocument(
    [
      ...groupsToAnnotations(metadata.groups || [], metadata.parentIds || {}),
      ...overlaysToAnnotations(metadata.annotations || []),
    ],
    skip
  );
}

export function annotationsToGroups(annotations) {
  const groups = [];
  const parentIds = {};
  const document = documentAnnotations(annotations);
  for (const a of document) {
    if (a?.type !== 'group') continue;
    groups.push({
      id: a.id,
      label: a.label || 'Group',
      description: a.description || '',
      position: a.position || { x: 0, y: 0 },
      style: a.size ? { width: a.size.w, height: a.size.h } : undefined,
      color: a.color ?? a.style?.color,
      textColor: a.textColor || '',
      // The same envelope fields every overlay kind's translator already
      // carries. A group could always be locked over MCP, but the flag stopped
      // here, so the canvas never saw it and the next save diffed it back to
      // its default. `z` is carried for the same reason and is now also read:
      // reorderNodesForParentChild sorts the groups bucket by `data.z`
      // ascending, so group paint order is z among groups, array order among
      // everything else.
      z: a.z ?? 0,
      locked: Boolean(a.locked),
      rotation: a.geometry?.rotation ?? 0,
      // Same server-owned same-field-conflict bookkeeping as every other
      // annotation kind (dec-annotation-field-patches-and-conflicts) — a
      // group is an ordinary annotation server-side (session_store.py's
      // version/field_versions handling is not type-scoped), so its label/
      // description/color are just as subject to a same-field race as any
      // generic annotation's content.
      version: a.version,
      field_versions: a.field_versions,
      created_by: a.created_by,
      updated_by: a.updated_by,
    });
    for (const m of a.member_node_ids || []) parentIds[m] = a.id;
  }
  return { groups, parentIds };
}

export function groupsToAnnotations(viewGroups, parentIds) {
  const membersByGroup = {};
  for (const [nodeId, groupId] of Object.entries(parentIds || {})) {
    (membersByGroup[groupId] = membersByGroup[groupId] || []).push(nodeId);
  }
  // A group is an annotation kind, so it answers to the same rule as the rest:
  // skip what cannot be read, report it, keep the others. Two distinct ways to
  // be unreadable are handled below, because they fail differently — a
  // primitive slips through silently, while a bad payload throws.
  const annotations = [];
  for (const g of viewGroups || []) {
    // A primitive entry must be refused explicitly. It does NOT throw on
    // `g.id` — a string or a number just yields undefined — so without this it
    // silently becomes a group annotation with a generated id, an empty label
    // and no members: a phantom box on the canvas, which is worse than the
    // skip, because nothing anywhere reports it.
    if (!g || typeof g !== 'object') {
      skippedAnnotation(g, new Error('group entry is not an object'));
      continue;
    }
    try {
      annotations.push(
        createAnnotation({
          id: g.id,
          type: 'group',
          position: g.position || { x: 0, y: 0 },
          label: g.label || '',
          description: g.description || '',
          color: g.color,
          textColor: g.textColor || '',
          size: g.style ? { w: g.style.width, h: g.style.height } : undefined,
          member_node_ids: membersByGroup[g.id] || [],
          z: g.z ?? 0,
          locked: Boolean(g.locked),
          rotation: g.rotation ?? 0,
          version: g.version,
          field_versions: g.field_versions,
          created_by: g.created_by,
          updated_by: g.updated_by,
        })
      );
    } catch (error) {
      skippedAnnotation(g, error);
    }
  }
  return annotations;
}

// The rest of the v1 annotation model (docs/ANNOTATION_CONTRACT.md) beyond
// note/label/line: text, shape, icon, vote_dot, image. Color lives
// under style.color (like label), and geometry.w/h lives in `geometry` for
// all five of these types — createAnnotation has no dedicated `size` payload
// field the way it does for note. `geometry.rotation` and `geometry.w/h` are
// both carried on every overlay of these kinds (not only the kinds the
// canvas currently renders as resizable) for the same reason as z/locked: a
// translator that dropped them would make the browser's next autosave diff
// the annotation back to rotation 0 / createAnnotation's 160x96 default,
// silently undoing what an agent or a collaborator had just set.
// `text` and `shape` additionally carry `style.fontSize`/`style.font`/
// `style.textAlign` (task-annotation-text-alignment-and-font) — the same
// reasoning applies: leaving any one of them out of either direction below
// would make the next autosave diff it back to its default, silently
// discarding a typography choice an agent or collaborator had just set (the
// "unsized-geometry clobber" class of bug this task's own node warns about).
// `shape` additionally carries `style.fill`/`style.border`
// (task-annotation-merge-frame-into-shape-rectangle) instead of `style.color`
// — each independently a colour or `'transparent'`, the setting that
// subsumes what the retired `frame` kind was.
// `heatmap` carries only its whole-number `intensity` beyond the envelope; its
// colour and transparency are both derived from that level.
// `reference` carries what it points at (`target_kind` + `target`) and what
// it shows (`label`, `icon`, an optional text-only `preview`) beyond the
// envelope. All of them must travel BOTH ways: dropping `target` on either
// leg would make the next autosave diff a live tile back to a broken one,
// and dropping `target_kind` would silently reclassify it — the
// "unsized-geometry clobber" class of bug, with a navigation target instead
// of a width.
const GENERIC_OVERLAY_TYPES = new Set([
  'text',
  'shape',
  'icon',
  'vote_dot',
  'image',
  'heatmap',
  'reference',
]);

function genericAnnotationToOverlay(a) {
  const overlay = {
    id: a.id,
    kind: a.type,
    position: a.position || { x: 0, y: 0 },
    color: a.style?.color,
    // Opacity (task-annotation-responsive-bottom-toolbox's edit-surface
    // half) — same `style.opacity` slot `freehand` has always used, now
    // read for every generic kind (text/shape/icon/vote_dot/image).
    opacity: a.style?.opacity,
    z: a.z ?? 0,
    locked: Boolean(a.locked),
    rotation: a.geometry?.rotation ?? 0,
    size: { w: a.geometry?.w ?? 0, h: a.geometry?.h ?? 0 },
    // Server-owned same-field-conflict bookkeeping (dec-annotation-field-
    // patches-and-conflicts) — the same envelope treatment as z/locked/
    // rotation above, not per-kind content. See this module's own note on
    // annotationsToOverlays/overlaysToAnnotations for why dropping it here
    // is the bug this carries through: sessionSyncClient.js's
    // diffAnnotationFields already reads `version` for `base_version` and
    // never diffs it as content — it just never received a real value.
    version: a.version,
    field_versions: a.field_versions,
    created_by: a.created_by,
    updated_by: a.updated_by,
  };
  if (a.type === 'text') {
    overlay.text = a.text || '';
    overlay.fontSize = a.style?.fontSize;
    // `font`/`textAlign` (task-annotation-text-alignment-and-font) live
    // under `style` alongside `fontSize`, not `content` — the same
    // convention `fontSize` already established for this kind, and the
    // `style` argument's own documented home for typography
    // (backend/service/mcp_tools.py's create_annotation/update_annotation
    // docstrings).
    overlay.font = a.style?.font;
    overlay.textAlign = a.style?.textAlign;
    overlay.attachment = a.attachment;
  } else if (a.type === 'shape') {
    overlay.shape = a.shape || 'rectangle';
    // Optional caption (task-annotation-doubleclick-to-edit-text) — same
    // empty-string default as every other kind's `text` field.
    overlay.text = a.text || '';
    // Caption typography (task-annotation-text-alignment-and-font) — new on
    // `shape`, same `style`-nested convention as `text`'s own fontSize above.
    overlay.fontSize = a.style?.fontSize;
    overlay.font = a.style?.font;
    overlay.textAlign = a.style?.textAlign;
    // Independent fill/border (task-annotation-merge-frame-into-shape-
    // rectangle) — `shape` no longer reads the generic `overlay.color` this
    // function sets above (that field survives only because every other
    // generic kind still uses it); the canvas package's GENERIC_OVERLAY_FIELDS
    // for `shape` no longer lists `color`, so an agent-set `style.color` on a
    // shape is simply not projected onto the live node, matching `frame`'s own
    // retirement rather than silently resurrecting it under a new name.
    overlay.fill = a.style?.fill;
    overlay.border = a.style?.border;
    // Mirroring (task-annotation-drag-to-draw), carried under `style` like the
    // rest of a shape's presentation. It is the ONLY way to aim a directional
    // variant — a triangle or a process arrow — because drawing it is what
    // sets it and there is no flip control anywhere else. Dropping it here
    // meant a shape came back from a reload pointing the other way, and a
    // collaborator never saw the aiming at all.
    overlay.flipX = Boolean(a.style?.flipX) || undefined;
    overlay.flipY = Boolean(a.style?.flipY) || undefined;
  } else if (a.type === 'icon') {
    overlay.icon = a.icon || 'circle';
    overlay.attachment = a.attachment;
  } else if (a.type === 'image') {
    overlay.image = a.image || {};
    overlay.alt = a.alt || '';
  } else if (a.type === 'heatmap') {
    overlay.intensity = a.intensity;
  } else if (a.type === 'reference') {
    // `?? null` rather than `|| null`: an unrecognised stored target kind is
    // carried through verbatim so the tile renders as broken, which is the
    // truth about it — coercing it to a known kind would make a broken
    // reference look live.
    overlay.target_kind = a.target_kind ?? null;
    overlay.target = a.target || '';
    overlay.label = a.label || '';
    overlay.icon = a.icon;
    if (a.preview) overlay.preview = a.preview;
  }
  return overlay;
}

function genericOverlayToAnnotation(o) {
  const input = {
    id: o.id,
    type: o.kind,
    position: o.position || { x: 0, y: 0 },
    z: o.z ?? 0,
    locked: Boolean(o.locked),
    rotation: o.rotation ?? 0,
    version: o.version,
    field_versions: o.field_versions,
    created_by: o.created_by,
    updated_by: o.updated_by,
  };
  // `text` and `shape` (task-annotation-text-alignment-and-font) both carry
  // fontSize/font/textAlign under `style`, mirroring `text`'s pre-existing
  // fontSize convention rather than the plain `{color}` every other generic
  // kind gets. `shape` carries `fill`/`border` instead of `color`
  // (task-annotation-merge-frame-into-shape-rectangle) — see
  // genericAnnotationToOverlay's comment on the same fields.
  input.style =
    o.kind === 'shape'
      ? {
          fill: o.fill,
          border: o.border,
          fontSize: o.fontSize,
          font: o.font,
          textAlign: o.textAlign,
          opacity: o.opacity,
          flipX: o.flipX,
          flipY: o.flipY,
        }
      : o.kind === 'text'
        ? {
            color: o.color,
            fontSize: o.fontSize,
            font: o.font,
            textAlign: o.textAlign,
            opacity: o.opacity,
          }
        : { color: o.color, opacity: o.opacity };
  if (o.kind === 'text') {
    input.text = o.text || '';
    input.attachment = o.attachment;
  } else if (o.kind === 'shape') {
    input.shape = o.shape || 'rectangle';
    input.text = o.text || '';
  } else if (o.kind === 'icon') {
    input.icon = o.icon || 'circle';
    input.attachment = o.attachment;
  } else if (o.kind === 'image') {
    input.image = o.image || {};
    input.alt = o.alt || '';
  } else if (o.kind === 'heatmap') {
    input.intensity = o.intensity;
  } else if (o.kind === 'reference') {
    input.target_kind = o.target_kind ?? null;
    input.target = o.target || '';
    input.label = o.label || '';
    input.icon = o.icon;
    if (o.preview) input.preview = o.preview;
  }
  if (o.size) input.size = o.size;
  return createAnnotation(input);
}

// freehand stores its sampled points as absolute model-space coordinates
// (design: same envelope as `line`'s from/to), but the canvas overlay/flow
// node shape needs `position` + points *relative* to it, the same anchor
// convention `line`'s dx/dy uses, so a plain ReactFlow drag (which only
// moves `position`) slides the whole stroke without this layer rewriting
// every point on every render. When a stored envelope position exists, it is
// the anchor: the first sampled point may differ from it, and deriving the
// overlay position from points[0] would rewrite geometry.x/y on a no-op
// browser round trip.
function freehandAnnotationToOverlay(a) {
  const rawPoints = Array.isArray(a.points) && a.points.length ? a.points : [{ x: 0, y: 0 }];
  const anchor = a.position || a.geometry || rawPoints[0];
  return {
    id: a.id,
    kind: 'freehand',
    position: { x: anchor.x, y: anchor.y },
    points: rawPoints.map((p) => {
      const point = { x: p.x - anchor.x, y: p.y - anchor.y };
      if (p.pressure != null) point.pressure = p.pressure;
      return point;
    }),
    color: a.style?.color,
    strokeWidth: a.strokeWidth,
    smoothing: a.smoothing ?? 0,
    opacity: a.style?.opacity,
    pointerType: a.pointerType,
    pressureSource: a.pressureSource,
    // geometry.w/h — a stroke's visual extent comes entirely from `points`,
    // never this field, but it is still stored data (same reasoning as
    // label/line above; freehand's own translator branch, unlike
    // GENERIC_OVERLAY_TYPES', had never carried it at all).
    size: { w: a.geometry?.w ?? 0, h: a.geometry?.h ?? 0 },
    z: a.z ?? 0,
    locked: Boolean(a.locked),
    rotation: a.geometry?.rotation ?? 0,
    version: a.version,
    field_versions: a.field_versions,
    created_by: a.created_by,
    updated_by: a.updated_by,
  };
}

function freehandOverlayToAnnotation(o) {
  const anchor = o.position || { x: 0, y: 0 };
  const rawPoints = Array.isArray(o.points) && o.points.length ? o.points : [{ x: 0, y: 0 }];
  const points = rawPoints.map((p) => {
    const point = { x: anchor.x + (p.x ?? 0), y: anchor.y + (p.y ?? 0) };
    if (p.pressure != null) point.pressure = p.pressure;
    return point;
  });
  const input = {
    id: o.id,
    type: 'freehand',
    position: { x: anchor.x, y: anchor.y },
    points,
    style: { color: o.color, opacity: o.opacity },
    strokeWidth: o.strokeWidth,
    smoothing: o.smoothing ?? 0,
    pointerType: o.pointerType,
    pressureSource: o.pressureSource,
    z: o.z ?? 0,
    locked: Boolean(o.locked),
    rotation: o.rotation ?? 0,
    version: o.version,
    field_versions: o.field_versions,
    created_by: o.created_by,
    updated_by: o.updated_by,
  };
  // Same geometry.w/h carry-through as label/line above — a stroke's shape
  // is `points`, not this field, but the stored value must still survive.
  if (o.size) input.size = o.size;
  return createAnnotation(input);
}

// label/line carry their visual style keys as named overlay fields (the
// canvas reads `color`/`fontSize`/`opacity` directly). Any other key in the
// stored `style` is agent-authored data the canvas has no control for; it
// rides along as `extraStyle` and is merged back underneath the named keys,
// or the browser's first write-back would persist the style without it
// (smallfix-label-overlay-drops-nonvisual-style-keys). Carried only when
// present, so a plain overlay does not grow an empty field.
const LABEL_STYLE_KEYS = ['color', 'fontSize', 'opacity'];
const LINE_STYLE_KEYS = ['color', 'opacity'];

function extraStyleOf(style, namedKeys) {
  if (!style || typeof style !== 'object') return undefined;
  const extra = { ...style };
  for (const key of namedKeys) delete extra[key];
  return Object.keys(extra).length > 0 ? extra : undefined;
}

// Note/label/arrow annotations round-trip between the server annotation model
// (design 3.1) and the canvas-shape overlay descriptors the GraphCanvas emits
// (via onSaveView) and consumes (via annotationsToRestore). Groups keep their
// own translation above; these cover the free-floating overlays from step 5.
export function annotationsToOverlays(annotations) {
  const out = [];
  const document = documentAnnotations(annotations);
  for (const a of document) {
    if (a?.type === 'note') {
      out.push({
        id: a.id,
        kind: 'note',
        position: a.position || { x: 0, y: 0 },
        text: a.text || '',
        color: a.color,
        fontSize: a.fontSize,
        // Opacity (task-annotation-responsive-bottom-toolbox's edit-surface
        // half) lives under `style` for every kind, freehand's pre-existing
        // convention — note's own `color`/`fontSize` stay top-level fields
        // (an established inconsistency this task does not touch), but a
        // brand-new field has no legacy shape to match, so it follows the
        // convention every other kind already uses.
        opacity: a.style?.opacity,
        size: a.size,
        z: a.z ?? 0,
        locked: Boolean(a.locked),
        rotation: a.geometry?.rotation ?? 0,
        version: a.version,
        field_versions: a.field_versions,
        created_by: a.created_by,
        updated_by: a.updated_by,
      });
    } else if (a?.type === 'label') {
      const overlay = {
        id: a.id,
        kind: 'label',
        position: a.position || { x: 0, y: 0 },
        text: a.text || '',
        color: a.style?.color,
        fontSize: a.style?.fontSize,
        opacity: a.style?.opacity,
        attachment: a.attachment,
        // geometry.w/h (task smallfix-browser-clobbers-unsized-annotation-
        // geometry): a label has no rendered box — its size is decided by
        // its text content, never by this field — but the value is still
        // stored data, and 0/absent is as real a value as any other. Carried
        // unconditionally like every GENERIC_OVERLAY_TYPES kind's `size`
        // above, or the browser's first save after loading this annotation
        // rewrites the stored geometry from 0 to createAnnotation's 160x96
        // default with no user resize involved.
        size: { w: a.geometry?.w ?? 0, h: a.geometry?.h ?? 0 },
        z: a.z ?? 0,
        locked: Boolean(a.locked),
        rotation: a.geometry?.rotation ?? 0,
        version: a.version,
        field_versions: a.field_versions,
        created_by: a.created_by,
        updated_by: a.updated_by,
      };
      const extraStyle = extraStyleOf(a.style, LABEL_STYLE_KEYS);
      if (extraStyle) overlay.extraStyle = extraStyle;
      out.push(overlay);
    } else if (a?.type === 'line') {
      const from = a.from || a.position || { x: 0, y: 0 };
      const to = a.to || { x: from.x + 160, y: from.y };
      const overlay = {
        id: a.id,
        kind: 'arrow',
        position: { x: from.x, y: from.y },
        dx: to.x - from.x,
        dy: to.y - from.y,
        color: a.style?.color,
        opacity: a.style?.opacity,
        startArrow: a.startArrow ?? false,
        endArrow: a.endArrow ?? true,
        // geometry.w/h — a line's visual shape is entirely from/to (dx/dy),
        // never this field, but it is still stored data. Same reasoning and
        // same clobber this carries the label's size above to avoid.
        size: { w: a.geometry?.w ?? 0, h: a.geometry?.h ?? 0 },
        z: a.z ?? 0,
        locked: Boolean(a.locked),
        rotation: a.geometry?.rotation ?? 0,
        version: a.version,
        field_versions: a.field_versions,
        created_by: a.created_by,
        updated_by: a.updated_by,
      };
      if (a.startAnchor) overlay.startAnchor = a.startAnchor;
      if (a.endAnchor) overlay.endAnchor = a.endAnchor;
      const extraStyle = extraStyleOf(a.style, LINE_STYLE_KEYS);
      if (extraStyle) overlay.extraStyle = extraStyle;
      // `start`/`end` (docs/ANNOTATION_CONTRACT.md's line-endpoint attachment,
      // distinct from the GUI-only startAnchor/endAnchor snap above) always
      // come back from createAnnotation as at least `{point}` — never
      // undefined — so forwarding them unconditionally would put a `start`/
      // `end` field on every arrow overlay, including ones nobody ever
      // attached, and would make that stored point rather than
      // `from`/`to`/`dx`/`dy` (the fields the canvas actually drags) look
      // authoritative. The attachment itself is the agent-authored state this
      // translator must not lose, so it is carried only when present.
      if (a.start?.attachment) overlay.start = a.start;
      if (a.end?.attachment) overlay.end = a.end;
      out.push(overlay);
    } else if (a?.type === 'freehand') {
      out.push(freehandAnnotationToOverlay(a));
    } else if (GENERIC_OVERLAY_TYPES.has(a?.type)) {
      out.push(genericAnnotationToOverlay(a));
    }
  }
  return out;
}

export function overlaysToAnnotations(overlays) {
  const annotations = [];
  for (const o of overlays || []) {
    try {
      if (!o || typeof o !== 'object') {
        throw new Error('overlay entry is not an object');
      }
      if (o.kind === 'note') {
        annotations.push(
          createAnnotation({
            id: o.id,
            type: 'note',
            position: o.position || { x: 0, y: 0 },
            text: o.text || '',
            color: o.color,
            fontSize: o.fontSize,
            style: { opacity: o.opacity },
            size: o.size,
            z: o.z ?? 0,
            locked: Boolean(o.locked),
            rotation: o.rotation ?? 0,
            version: o.version,
            field_versions: o.field_versions,
            created_by: o.created_by,
            updated_by: o.updated_by,
          })
        );
        continue;
      }
      if (o.kind === 'label') {
        const input = {
          id: o.id,
          type: 'label',
          position: o.position || { x: 0, y: 0 },
          text: o.text || '',
          style: { ...o.extraStyle, color: o.color, fontSize: o.fontSize, opacity: o.opacity },
          attachment: o.attachment,
          z: o.z ?? 0,
          locked: Boolean(o.locked),
          rotation: o.rotation ?? 0,
          version: o.version,
          field_versions: o.field_versions,
          created_by: o.created_by,
          updated_by: o.updated_by,
        };
        // Carry the overlay's geometry.w/h through (mirrors
        // genericOverlayToAnnotation's `if (o.size) input.size = o.size`) —
        // an overlay that never carried a `size` at all (a brand-new,
        // never-persisted label) still gets createAnnotation's normal
        // creation-time default, which is correct; one that did (from
        // annotationsToOverlays above, or an agent-set value) must not be
        // silently replaced by that default on this leg.
        if (o.size) input.size = o.size;
        annotations.push(createAnnotation(input));
        continue;
      }
      if (o.kind === 'freehand') {
        annotations.push(freehandOverlayToAnnotation(o));
        continue;
      }
      if (GENERIC_OVERLAY_TYPES.has(o.kind)) {
        annotations.push(genericOverlayToAnnotation(o));
        continue;
      }
      if (o.kind !== 'arrow') {
        throw new Error(`Unsupported overlay kind: ${o.kind || '<missing>'}`);
      }
      // arrow: store both endpoints as absolute points (design 3.1)
      const from = o.position || { x: 0, y: 0 };
      const dx = o.dx ?? 160;
      const dy = o.dy ?? 0;
      const ann = {
        id: o.id,
        type: 'line',
        position: { x: from.x, y: from.y },
        from: { x: from.x, y: from.y },
        to: { x: from.x + dx, y: from.y + dy },
        style: { ...o.extraStyle, color: o.color, opacity: o.opacity },
        startArrow: o.startArrow ?? false,
        endArrow: o.endArrow ?? true,
        z: o.z ?? 0,
        locked: Boolean(o.locked),
        rotation: o.rotation ?? 0,
        version: o.version,
        field_versions: o.field_versions,
        created_by: o.created_by,
        updated_by: o.updated_by,
      };
      if (o.startAnchor) ann.startAnchor = o.startAnchor;
      if (o.endAnchor) ann.endAnchor = o.endAnchor;
      // Carry an attached endpoint's `start`/`end` back onto the annotation
      // (see the matching comment in annotationsToOverlays above) so the
      // attachment an agent set survives this leg too, instead of being
      // rebuilt as a bare point by annotationModel.js's normalizeEndpoint.
      if (o.start) ann.start = o.start;
      if (o.end) ann.end = o.end;
      // Same geometry.w/h carry-through as label above — a line's shape is
      // from/to, not this field, but the stored value must still survive.
      if (o.size) ann.size = o.size;
      annotations.push(createAnnotation(ann));
    } catch (error) {
      skippedOverlay(o, error);
    }
  }
  return annotations;
}
