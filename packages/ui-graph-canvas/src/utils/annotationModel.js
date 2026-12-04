export const ANNOTATION_SCHEMA_VERSION = 1;

export const ANNOTATION_TYPES = Object.freeze([
  'note',
  'text',
  'label',
  'line',
  'group',
  'shape',
  'icon',
  'vote_dot',
  'image',
  'freehand',
  'heatmap',
  'reference',
]);

// A heat-map circle's intensity is a whole level from 0 (invisible) to 10
// (strongest red) — docs/ANNOTATION_CONTRACT.md's "Heat-map circles".
// Mirrors HEATMAP_* in backend/core/session_annotations.py.
export const HEATMAP_MIN_INTENSITY = 0;
export const HEATMAP_MAX_INTENSITY = 10;
export const HEATMAP_DEFAULT_INTENSITY = 5;
export const HEATMAP_DEFAULT_DIAMETER = 160;

// Clamp and round whatever is stored into a whole level. A browser's op batch
// reaches the store without the MCP tool's strict check, so a stored value can
// be anything; reading it this way means every client draws the same level
// for the same stored value. Anything non-numeric reads as the default.
export function normalizeHeatmapIntensity(value) {
  const number = typeof value === 'string' && value.trim() !== '' ? Number(value) : value;
  if (typeof number !== 'number' || !Number.isFinite(number)) return HEATMAP_DEFAULT_INTENSITY;
  return Math.min(HEATMAP_MAX_INTENSITY, Math.max(HEATMAP_MIN_INTENSITY, Math.round(number)));
}

// The three things a `reference` annotation may point at
// (docs/ANNOTATION_CONTRACT.md's "Reference tiles"). Mirrors
// REFERENCE_TARGET_KINDS in backend/core/session_annotations.py.
export const REFERENCE_TARGET_KINDS = Object.freeze(['session', 'url', 'resource']);

const REFERENCE_TARGET_KIND_SET = new Set(REFERENCE_TARGET_KINDS);

// The only schemes a `url` reference's target may be rendered as an
// activatable link with. Mirrors REFERENCE_SAFE_URL_SCHEMES in
// backend/core/session_annotations.py — an allowlist on both sides, so a
// scheme nobody thought to name is refused rather than drawn as a link.
export const REFERENCE_SAFE_URL_SCHEMES = Object.freeze(['http:', 'https:']);

const REFERENCE_SAFE_URL_SCHEME_SET = new Set(REFERENCE_SAFE_URL_SCHEMES);

/**
 * Whether `value` is a URL this package may render as an activatable link.
 *
 * The backend gate (`reference_url_error`) is the one that decides what may
 * be *stored*; this is the renderer's own independent check on what it may
 * *draw as clickable*, deliberately duplicated rather than trusted. A stored
 * annotation reaches the canvas from session state, a saved view, a remote
 * collaborator's op or a host that hydrated it from somewhere else — so a
 * canvas that drew whatever it was handed would turn any gap in any of those
 * paths into a `javascript:` link under the user's cursor. Returning false
 * here is what makes such a reference render in its broken state instead.
 *
 * Control characters are rejected outright, not stripped: a browser removes
 * a tab or newline before resolving `java\tscript:alert(1)`, so a check that
 * normalises first and asks afterwards passes exactly the string the browser
 * then runs.
 */
// An explicit `scheme://` followed by the start of a real authority. Checked
// on the RAW string, before `new URL` ever sees it, because the WHATWG parser
// repairs these forms into a different destination rather than rejecting them:
//   `http:///path`      -> `http://path/`      (re-reads the path as the host!)
//   `https:/example.org` -> `https://example.org/` (infers the missing slash)
// The first is the dangerous one — a tile would open somewhere its author
// never wrote — and neither is something an author can have meant. Requiring
// the authority up front also closes the gap where this side and the backend
// gate (`reference_url_error`, which parses with the lenient `urlsplit`) read
// the same string as different destinations.
const REFERENCE_EXPLICIT_AUTHORITY = /^https?:\/\/[^/?#]/i;

// The whitespace a target may not contain, and the set trimmed from its ends.
// Enumerated rather than written `\s` because the backend runs the same gate
// in Python and the two languages disagree: `\s` matches U+FEFF where
// `str.isspace()` does not, and `str.isspace()` is true for U+0085 (NEL)
// where `\s` is not — and `trim()` and `str.strip()` split the same way.
// Round 3 of the review loop measured both directions costing a real defect;
// `REFERENCE_WHITESPACE_CHARS` in backend/core/session_annotations.py carries
// the full note. It is the union of the two notions less the C0 separators
// U+001C-U+001F, which the control-character check above already refuses, so
// each side still refuses everything either language calls whitespace — by
// two checks rather than by this class alone. The characters are listed in
// docs/fixtures/reference_url_gate.json, which both sides drive.
export const REFERENCE_WHITESPACE_CLASS =
  '\\u0009\\u000a\\u000b\\u000c\\u000d\\u0020\\u0085\\u00a0\\u1680' +
  '\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff';
const REFERENCE_WHITESPACE_RE = new RegExp(`[${REFERENCE_WHITESPACE_CLASS}]`, 'u');
const REFERENCE_WHITESPACE_TRIM_RE = new RegExp(
  `^[${REFERENCE_WHITESPACE_CLASS}]+|[${REFERENCE_WHITESPACE_CLASS}]+$`,
  'gu'
);

/** Trim a reference target with the gate's own whitespace set, not `trim()`. */
export function trimReferenceTarget(value) {
  if (typeof value !== 'string') return '';
  return value.replace(REFERENCE_WHITESPACE_TRIM_RE, '');
}

export function isSafeReferenceUrl(value) {
  if (typeof value !== 'string') return false;
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001f\u007f]/.test(value)) return false;
  const candidate = trimReferenceTarget(value);
  if (!candidate) return false;
  // Whitespace anywhere in the trimmed target, read off the same enumerated
  // set the backend gate (`reference_url_error`) uses. The WHATWG parser
  // tolerates a space in a path or query and rejects one in a host, so
  // without this the two sides disagreed in BOTH directions — see that
  // function's comment for what each direction costs. A real URL
  // percent-encodes its spaces, and `%20` passes.
  if (REFERENCE_WHITESPACE_RE.test(candidate)) return false;
  if (!REFERENCE_EXPLICIT_AUTHORITY.test(candidate)) return false;
  // Browsers skip leading slashes and backslashes, then treat either as a
  // path separator. Inspect the raw authority too, since URL drops empty userinfo.
  const authority = candidate
    .slice(candidate.indexOf(':') + 1)
    .replace(/^[/\\]+/, '')
    .split(/[/\\?#]/, 1)[0];
  if (/@|%40/i.test(authority)) return false;
  let parsed;
  try {
    parsed = new URL(candidate);
  } catch {
    // No base is passed on purpose: a relative or scheme-relative target has
    // no scheme of its own, and resolving it against the app's own origin
    // would let an innocuous-looking tile point back into the app.
    return false;
  }
  if (!REFERENCE_SAFE_URL_SCHEME_SET.has(parsed.protocol)) return false;
  if (!parsed.hostname) return false;
  if (parsed.username || parsed.password) return false;
  // A port is optional, but a present one must be a real port. WHATWG accepts
  // `:0`; the backend does not, and a tile pointing at port 0 opens nothing.
  if (parsed.port !== '' && !(Number(parsed.port) >= 1 && Number(parsed.port) <= 65535)) {
    return false;
  }
  return true;
}

export function normalizeReferenceTargetKind(value) {
  return REFERENCE_TARGET_KIND_SET.has(value) ? value : null;
}

/**
 * Why a reference cannot be opened, or `null` when it can.
 *
 * `'missing'` — no target kind, or no target at all.
 * `'unsafe'`  — a url target this package will not render as a link.
 * Anything the *host* knows is unresolvable (a session that no longer
 * exists, a resource node that was deleted) is not visible from here; the
 * host reports those separately, and GenericAnnotationNode folds the two
 * together into one broken state.
 */
export function referenceTargetProblem(data = {}) {
  const kind = normalizeReferenceTargetKind(data.target_kind);
  const target = trimReferenceTarget(data.target);
  if (!kind || !target) return 'missing';
  if (kind === 'url' && !isSafeReferenceUrl(data.target)) return 'unsafe';
  return null;
}

// The default on-canvas box for a reference tile — it shows a badge, a label
// and, when present, a preview line, so it is wider than tall. Mirrors
// DEFAULT_REFERENCE_SIZE in backend/core/session_annotations.py.
export const REFERENCE_DEFAULT_SIZE = Object.freeze({ w: 220, h: 72 });

// The shape variants `content.shape` accepts (docs/ANNOTATION_CONTRACT.md).
// Every one renders as its own distinct visual in GenericAnnotationNode.
export const ANNOTATION_SHAPES = Object.freeze([
  'rectangle',
  'circle',
  'triangle',
  'rhombus',
  'hexagon',
  'process_arrow',
]);

const SHAPE_SET = new Set(ANNOTATION_SHAPES);

// Resolve the spellings a human or an agent plausibly writes for the same
// variant ("Process Arrow", "process-arrow", "processArrow") to the one
// canonical name the renderer keys off, so a shape does not silently fall back
// to a rectangle over punctuation. A name outside the set is kept verbatim —
// an agent's payload is never rewritten into a different shape — and renders
// with the rectangle fallback.
export function normalizeShapeName(value) {
  if (typeof value !== 'string') return 'rectangle';
  const trimmed = value.trim();
  if (!trimmed) return 'rectangle';
  const candidate = trimmed
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/([A-Z]+)([A-Z][a-z])/g, '$1_$2')
    .replace(/[\s-]+/g, '_')
    .toLowerCase();
  return SHAPE_SET.has(candidate) ? candidate : trimmed;
}

const TYPE_SET = new Set(ANNOTATION_TYPES);
const LEGACY_KIND_ALIASES = Object.freeze({ arrow: 'line' });
const DEFAULT_SIZE = Object.freeze({ w: 160, h: 96 });
const DEFAULT_LINE_DELTA = Object.freeze({ x: 160, y: 0 });
const DEFAULT_FREEHAND_STROKE_WIDTH = 2;

// Semantic default layer at creation (task-annotation-render-direct-
// manipulation's remaining scope: "semantic default layers - a per-kind
// default z at creation", docs/ANNOTATION_CONTRACT.md's "Layer order").
// Every kind still starts at 0 except `shape` (and `heatmap`, below): a shape is the decorative
// kind most often used as a background/frame other annotations get drawn
// over (the merged-in `frame` look — a transparent fill with a coloured
// border — being the clearest case), so it starts one layer below the 0
// every graph node and every other annotation kind is created at. That is
// exactly the relationship "send to back" already produces for a shape
// manually (see the Layer order section); this makes it the annotation's
// starting position instead of a step a user has to take themselves.
// Deliberately narrow: every other kind (including `image`, which can also
// serve as a backdrop) is left at 0 rather than guessed into a tier the
// contract's own worked example never describes — see the Layer order
// section for the full reasoning, including why `group` is excluded here
// even though dec-annotation-group-background-layering also wants it behind
// everything (group's paint order does not read `z` at all today, so a
// default here would be inert; that follow-up task owns its own mechanism).
// Both annotation-creation paths (this model and GraphCanvas.jsx's own node
// builder) apply the identical mapping, so a GUI-created and an MCP/REST-
// created shape start on the same layer.
//
// `heatmap` starts on the same layer as `shape`, for the same reason: a heat
// field is a backdrop. Drawn over graph nodes it would tint them and take
// their clicks, which a marking meant to sit underneath content should not.
export const DEFAULT_ANNOTATION_Z_BY_TYPE = Object.freeze({ shape: -1, heatmap: -1 });

export function defaultAnnotationZ(type) {
  return DEFAULT_ANNOTATION_Z_BY_TYPE[type] ?? 0;
}

function isPlainObject(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function finiteNumber(value, fallback = 0) {
  return Number.isFinite(value) ? value : fallback;
}

function clone(value) {
  if (value === undefined) return undefined;
  return JSON.parse(JSON.stringify(value));
}

function normalizePoint(point, fallback = { x: 0, y: 0 }) {
  const source = isPlainObject(point) ? point : fallback;
  return {
    x: finiteNumber(source.x, fallback.x || 0),
    y: finiteNumber(source.y, fallback.y || 0),
  };
}

function clamp01(value, fallback = 0) {
  return Math.min(1, Math.max(0, finiteNumber(value, fallback)));
}

// A single sampled freehand point: model-space x/y plus optional pressure
// (0-1, from the pointer device) — pressure is omitted rather than defaulted
// to 1 so a renderer/exporter can tell "no pressure data" apart from
// "full pressure".
function normalizeFreehandPoint(point) {
  const source = isPlainObject(point) ? point : {};
  const out = { x: finiteNumber(source.x, 0), y: finiteNumber(source.y, 0) };
  if (Number.isFinite(source.pressure)) out.pressure = clamp01(source.pressure);
  return out;
}

function normalizeSize(size, fallback = DEFAULT_SIZE) {
  const source = isPlainObject(size) ? size : {};
  const width = source.w ?? source.width;
  const height = source.h ?? source.height;
  return {
    w: Math.max(0, finiteNumber(width, fallback.w)),
    h: Math.max(0, finiteNumber(height, fallback.h)),
  };
}

function normalizeGeometry(annotation, fallbackSize = DEFAULT_SIZE) {
  const position = normalizePoint(annotation.position || annotation.geometry);
  const size = normalizeSize(annotation.size || annotation.geometry, fallbackSize);
  const geometry = isPlainObject(annotation.geometry) ? annotation.geometry : {};
  return {
    x: finiteNumber(geometry.x, position.x),
    y: finiteNumber(geometry.y, position.y),
    w: Math.max(0, finiteNumber(geometry.w ?? geometry.width, size.w)),
    h: Math.max(0, finiteNumber(geometry.h ?? geometry.height, size.h)),
    rotation: finiteNumber(geometry.rotation, finiteNumber(annotation.rotation, 0)),
  };
}

function normalizeEndpoint(endpoint, fallbackPoint) {
  if (!isPlainObject(endpoint)) return { point: normalizePoint(fallbackPoint) };
  const out = {
    point: normalizePoint(endpoint.point || endpoint.position || endpoint, fallbackPoint),
  };
  // `target_id` may be given directly on the endpoint as a shorthand for
  // `attachment: { target_id }`. Route both through normalizeAttachment so a
  // shorthand endpoint gets the same id coercion and anchor/offset support as
  // one written with an explicit `attachment` object.
  const attachment = normalizeAttachment(endpoint.attachment || endpoint);
  if (attachment) out.attachment = attachment;
  return out;
}

function normalizeAttachment(attachment) {
  if (!isPlainObject(attachment)) return undefined;
  const targetId =
    attachment.target_id || attachment.targetId || attachment.node_id || attachment.nodeId;
  if (!targetId) return undefined;
  return {
    target_id: String(targetId),
    target_type: attachment.target_type || attachment.targetType || 'node',
    anchor: attachment.anchor || attachment.side || undefined,
    offset: attachment.offset ? normalizePoint(attachment.offset) : undefined,
  };
}

function normalizeType(annotation) {
  const raw = annotation.type || annotation.kind;
  const type = LEGACY_KIND_ALIASES[raw] || raw;
  if (!TYPE_SET.has(type)) throw new Error(`Unsupported annotation type: ${raw || '<missing>'}`);
  return type;
}

function withTypePayload(annotation, type, geometry) {
  if (type === 'note') {
    return {
      text: annotation.text || '',
      color: annotation.color,
      fontSize: annotation.fontSize,
      size: normalizeSize(annotation.size || geometry),
    };
  }
  if (type === 'text' || type === 'label') {
    return {
      text: annotation.text || annotation.label || '',
      attachment: normalizeAttachment(annotation.attachment || annotation.anchor),
    };
  }
  if (type === 'line') {
    const from = normalizePoint(annotation.from || annotation.position || geometry);
    const to = normalizePoint(annotation.to, {
      x: from.x + finiteNumber(annotation.dx, DEFAULT_LINE_DELTA.x),
      y: from.y + finiteNumber(annotation.dy, DEFAULT_LINE_DELTA.y),
    });
    return {
      from,
      to,
      start: normalizeEndpoint(annotation.start || annotation.startEndpoint, from),
      end: normalizeEndpoint(annotation.end || annotation.endEndpoint, to),
      startArrow: annotation.startArrow ?? false,
      endArrow: annotation.endArrow ?? true,
      startAnchor: annotation.startAnchor,
      endAnchor: annotation.endAnchor,
    };
  }
  if (type === 'group') {
    return {
      label: annotation.label || '',
      description: annotation.description || '',
      color: annotation.color ?? annotation.style?.color,
      // '' means "automatic" (contrast-derived in GroupNode), not a colour.
      textColor: typeof annotation.textColor === 'string' ? annotation.textColor : '',
      size: normalizeSize(annotation.size || geometry),
      member_node_ids: Array.isArray(annotation.member_node_ids)
        ? [...annotation.member_node_ids]
        : [],
    };
  }
  if (type === 'shape') {
    // `text` is optional caption content added by
    // task-annotation-doubleclick-to-edit-text — a shape with none keeps
    // rendering exactly as before, but a caption survives normalization
    // (and therefore session save/reload) the same way `text`/`label`'s own
    // content field does.
    return { shape: normalizeShapeName(annotation.shape), text: annotation.text || '' };
  }
  if (type === 'icon') {
    return {
      icon: annotation.icon || annotation.icon_name || 'circle',
      attachment: normalizeAttachment(annotation.attachment),
    };
  }
  if (type === 'vote_dot') {
    // A vote dot is a plain coloured dot (task-annotation-vote-dot-simplify):
    // no payload fields of its own beyond the shared envelope (colour lives
    // in `style`, handled generically by `createAnnotation` above). A stored
    // `value` or `attachment` from before this change is dropped here —
    // deliberately, with no migration (nobody used the annotation feature
    // yet) — rather than carried forward unread.
    return {};
  }
  if (type === 'heatmap') {
    return { intensity: normalizeHeatmapIntensity(annotation.intensity) };
  }
  if (type === 'reference') {
    // Every field is carried, including an unrecognised target kind and an
    // unsafe target: normalising either away would hide a broken reference
    // instead of showing it as broken, and silently rewriting a target is
    // how a tile ends up pointing somewhere the author never chose.
    // `referenceTargetProblem` is what reads them back.
    const preview = isPlainObject(annotation.preview) ? clone(annotation.preview) : undefined;
    return {
      target_kind: annotation.target_kind ?? null,
      target: typeof annotation.target === 'string' ? annotation.target : '',
      label: annotation.label || '',
      icon: annotation.icon || undefined,
      ...(preview ? { preview } : {}),
    };
  }
  if (type === 'image') {
    return {
      image: clone(annotation.image || {}),
      alt: annotation.alt || '',
    };
  }
  if (type === 'freehand') {
    const rawPoints = Array.isArray(annotation.points) ? annotation.points : [];
    const points = rawPoints.map(normalizeFreehandPoint);
    // A stroke always needs at least one point to anchor its position; an
    // empty draw (e.g. a discarded/aborted stroke) falls back to the
    // annotation's own position/geometry instead of producing a pointless
    // annotation with no visible geometry.
    if (points.length === 0) points.push(normalizePoint(annotation.position || geometry));
    return {
      points,
      smoothing: clamp01(annotation.smoothing, 0),
      strokeWidth: Math.max(
        0.5,
        finiteNumber(annotation.strokeWidth, DEFAULT_FREEHAND_STROKE_WIDTH)
      ),
      pointerType: annotation.pointerType || undefined,
      pressureSource: annotation.pressureSource || undefined,
    };
  }
  return {};
}

export function createAnnotation(input = {}) {
  const id =
    input.id || `annotation-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
  const type = normalizeType(input);
  const geometry = normalizeGeometry(
    input,
    type === 'heatmap'
      ? { w: HEATMAP_DEFAULT_DIAMETER, h: HEATMAP_DEFAULT_DIAMETER }
      : type === 'reference'
        ? REFERENCE_DEFAULT_SIZE
        : DEFAULT_SIZE
  );
  const style = clone(input.style) || {};
  if (input.color !== undefined && style.color === undefined) style.color = input.color;
  const payload = withTypePayload(input, type, geometry);
  const annotation = {
    id: String(id),
    type,
    kind: type,
    geometry,
    position: { x: geometry.x, y: geometry.y },
    style,
    z: finiteNumber(input.z, defaultAnnotationZ(type)),
    locked: Boolean(input.locked),
    ...payload,
  };
  // `version`/`field_versions` are server-owned same-field-conflict bookkeeping
  // (dec-annotation-field-patches-and-conflicts), not per-kind content — the
  // same fixed-field copy-through `created_by`/`updated_by`/`created_at`/
  // `updated_at` already get, not the per-kind `withTypePayload` whitelist
  // above. Carried through unconditionally when present, never defaulted or
  // invented: this file has no notion of "the server hasn't seen this yet"
  // vs. "this is stale", so it must not manufacture a version an annotation
  // was never actually assigned. Without this, every browser round trip
  // (hydrate -> canvas -> autosave) silently dropped both fields, so a
  // same-field conflict a collaborator's write should have caught instead
  // merged unconditionally — the bug smallfix-annotation-version-dropped-by-
  // browser-pipeline fixes.
  for (const key of [
    'created_by',
    'updated_by',
    'created_at',
    'updated_at',
    'version',
    'field_versions',
  ]) {
    if (input[key] !== undefined) annotation[key] = input[key];
  }
  return annotation;
}

export function createAnnotationDocument(input) {
  if (Array.isArray(input)) return normalizeAnnotationDocument({ annotations: input });
  return normalizeAnnotationDocument(input || {});
}

/**
 * Normalise a stored annotation document, skipping entries that cannot be
 * normalised at all.
 *
 * `createAnnotation` throws for an unrecognised type, and this function used to
 * let that escape — so a single stored annotation of a kind this version does
 * not know made the whole document unreadable, which in the app means the
 * session fails to open. That is a far worse outcome than the one it was
 * guarding against: the user loses everything rather than one decoration.
 *
 * Annotation kinds are allowed to change without migrating what is stored
 * (nobody uses the feature yet), so meeting an unknown one is an expected
 * condition, not a corrupt document. It is dropped here rather than carried
 * further: the canvas filters unknown kinds out before rendering anyway, so
 * keeping it would only defer the same discard to a place with less context.
 *
 * `onSkipped` lets a caller report what was dropped instead of it vanishing
 * silently.
 */
export function normalizeAnnotationDocument(input = {}, { onSkipped } = {}) {
  const rawAnnotations = Array.isArray(input) ? input : input.annotations || [];
  const annotations = [];
  for (const annotation of rawAnnotations) {
    try {
      annotations.push(createAnnotation(annotation));
    } catch (error) {
      onSkipped?.(annotation, error);
    }
  }
  return { schema_version: ANNOTATION_SCHEMA_VERSION, annotations };
}

function replaceAnnotation(doc, nextAnnotation) {
  return {
    ...doc,
    annotations: doc.annotations.map((annotation) =>
      annotation.id === nextAnnotation.id ? nextAnnotation : annotation
    ),
  };
}

function removeAnnotation(doc, id) {
  return { ...doc, annotations: doc.annotations.filter((annotation) => annotation.id !== id) };
}

function requireAnnotation(doc, id) {
  const annotation = doc.annotations.find((item) => item.id === id);
  if (!annotation) throw new Error(`Annotation not found: ${id}`);
  return annotation;
}

function normalizePatch(annotation, patch = {}) {
  return createAnnotation({
    ...annotation,
    ...clone(patch),
    id: annotation.id,
    type: patch.type || annotation.type,
  });
}

export function applyAnnotationOperation(documentInput, operation) {
  const doc = normalizeAnnotationDocument(documentInput);
  if (!isPlainObject(operation) || !operation.type)
    throw new Error('Annotation operation type is required');
  if (operation.type === 'create') {
    const annotation = createAnnotation(operation.annotation || operation.value || {});
    if (doc.annotations.some((item) => item.id === annotation.id)) {
      throw new Error(`Annotation already exists: ${annotation.id}`);
    }
    return {
      document: { ...doc, annotations: [...doc.annotations, annotation] },
      inverse: { type: 'delete', id: annotation.id, previous: annotation },
    };
  }
  if (operation.type === 'update') {
    const previous = requireAnnotation(doc, operation.id);
    const next = normalizePatch(previous, operation.patch || {});
    return {
      document: replaceAnnotation(doc, next),
      inverse: { type: 'update', id: previous.id, patch: previous },
    };
  }
  if (operation.type === 'transform') {
    const previous = requireAnnotation(doc, operation.id);
    const geometry = { ...previous.geometry, ...clone(operation.geometry || {}) };
    const next = normalizePatch(previous, { geometry, position: { x: geometry.x, y: geometry.y } });
    return {
      document: replaceAnnotation(doc, next),
      inverse: { type: 'transform', id: previous.id, geometry: previous.geometry },
    };
  }
  if (operation.type === 'reorder') {
    const previous = requireAnnotation(doc, operation.id);
    const next = normalizePatch(previous, { z: finiteNumber(operation.z, previous.z) });
    return {
      document: replaceAnnotation(doc, next),
      inverse: { type: 'reorder', id: previous.id, z: previous.z },
    };
  }
  if (operation.type === 'lock') {
    const previous = requireAnnotation(doc, operation.id);
    const next = normalizePatch(previous, { locked: Boolean(operation.locked) });
    return {
      document: replaceAnnotation(doc, next),
      inverse: { type: 'lock', id: previous.id, locked: previous.locked },
    };
  }
  if (operation.type === 'duplicate') {
    const previous = requireAnnotation(doc, operation.id);
    const duplicate = createAnnotation({
      ...previous,
      id: operation.new_id || `${previous.id}-copy`,
    });
    return {
      document: { ...doc, annotations: [...doc.annotations, duplicate] },
      inverse: { type: 'delete', id: duplicate.id, previous: duplicate },
    };
  }
  if (operation.type === 'delete') {
    const previous = requireAnnotation(doc, operation.id);
    return {
      document: removeAnnotation(doc, operation.id),
      inverse: { type: 'create', annotation: previous },
    };
  }
  if (operation.type === 'clear') {
    return {
      document: { ...doc, annotations: [] },
      inverse: { type: 'restore', annotations: doc.annotations },
    };
  }
  if (operation.type === 'restore') {
    return {
      document: normalizeAnnotationDocument({ annotations: operation.annotations || [] }),
      inverse: { type: 'clear' },
    };
  }
  throw new Error(`Unsupported annotation operation: ${operation.type}`);
}

export function migrateLegacyAnnotations(input) {
  return normalizeAnnotationDocument(input).annotations;
}
