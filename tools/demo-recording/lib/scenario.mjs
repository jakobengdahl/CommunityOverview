import { readFileSync } from 'node:fs';

/**
 * Scenario files: loading, validation and the planned timeline.
 *
 * A scenario is a list of steps, each with a fixed time slot (`durationMs`).
 * The recorder holds every step to its slot, so the timeline computed here is
 * the one the video follows and the one the captions are generated from.
 */

export const VIEWPORT = { width: 1600, height: 900 };
export const LANGUAGES = ['en', 'sv'];

/**
 * Video frame size for a capture scale: the page keeps its 1600x900 layout and
 * is rendered at `scale` device pixels per CSS pixel, so 1.2 gives a true
 * 1920x1080 frame rather than an upscaled one. H.264 with yuv420p needs even
 * dimensions.
 */
export function captureSize(scale) {
  const exact = [VIEWPORT.width * scale, VIEWPORT.height * scale];
  const size = exact.map(Math.round);
  if (
    !(scale >= 1 && scale <= 4) ||
    exact.some((n, i) => Math.abs(n - size[i]) > 1e-6) ||
    size.some((n) => n % 2 !== 0)
  ) {
    throw new Error(
      `capture scale ${scale} must be 1-4 and give even whole-pixel sizes (1.2 gives 1920x1080)`
    );
  }
  return { width: size[0], height: size[1] };
}

export const DEFAULT_MOVE_MS = 700;
export const DEFAULT_TYPE_DELAY_MS = 70;
// How long an optional preparation step waits for its target before skipping.
export const OPTIONAL_WAIT_MS = 1500;
// How long a click holds the button down; the recorder sleeps it on every click.
export const PRESS_MS = 90;
// What a slot must leave over after its planned cursor and typing time, for
// page reactions and network round trips on a local server. A sequence gets it
// once per entry that acts on the page, as the same steps standalone would.
const SLOT_HEADROOM_MS = 300;

const ACTIONS = {
  open: { required: ['path'] },
  click: { required: ['target'] },
  move: { required: ['target'] },
  type: { required: ['target', 'text'] },
  press: { required: ['key'] },
  drag: { required: ['from', 'to'] },
  pause: { required: [] },
  dblclick: { required: ['target'] },
  wait: { required: ['ms'] },
  sequence: { required: ['steps'] },
};
// What a sequence may chain inside its one slot, and what an open step may run
// silently behind the title card before the prepared view is shown.
const SEQUENCE_ACTIONS = ['click', 'dblclick', 'move', 'type', 'press', 'drag', 'wait'];
const PREPARE_ACTIONS = ['click', 'dblclick', 'press', 'wait'];
// Fields that belong to the enclosing step, never to a sequence or preparation entry.
const SLOT_FIELDS = ['id', 'durationMs', 'caption', 'sentenceIndex', 'slide'];
const HANDLES = ['source', 'target'];
const ID_PATTERN = /^[a-z0-9]+(-[a-z0-9]+)*$/;

function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function isNonEmptyString(value) {
  return typeof value === 'string' && value.trim() !== '';
}

function isAppPath(path) {
  if (
    !isNonEmptyString(path) ||
    !path.startsWith('/') ||
    path.startsWith('//') ||
    /[\\\r\n\t]/.test(path)
  )
    return false;
  try {
    return new URL(path, 'http://localhost').origin === 'http://localhost';
  } catch {
    return false;
  }
}

/** A repo-relative path to a file of one type that stays inside the repo. */
function isRepoPath(path, extension) {
  return (
    isNonEmptyString(path) &&
    path.endsWith(extension) &&
    !path.startsWith('/') &&
    !/^[a-zA-Z]:/.test(path) &&
    !path.split(/[\\/]/).includes('..')
  );
}

function isViewportPoint(point) {
  return (
    isPlainObject(point) &&
    Number.isInteger(point.x) &&
    Number.isInteger(point.y) &&
    point.x >= 0 &&
    point.x < VIEWPORT.width &&
    point.y >= 0 &&
    point.y < VIEWPORT.height
  );
}

function checkTarget(target, where, errors) {
  if (!isPlainObject(target)) {
    errors.push(`${where} must be an object with "selector", "node" or "point"`);
    return;
  }
  const kinds = ['selector', 'node', 'point'].filter((kind) => target[kind] !== undefined);
  if (kinds.length !== 1) {
    errors.push(`${where} needs exactly one of "selector", "node" or "point"`);
    return;
  }
  if (kinds[0] === 'point' && !isViewportPoint(target.point)) {
    errors.push(
      `${where}.point must be integer x, y inside the ${VIEWPORT.width}x${VIEWPORT.height} viewport`
    );
  } else if (kinds[0] !== 'point' && !isNonEmptyString(target[kinds[0]])) {
    errors.push(`${where}.${kinds[0]} must be non-empty text`);
  }
  if (target.handle !== undefined && (kinds[0] !== 'node' || !HANDLES.includes(target.handle))) {
    errors.push(`${where}.handle must be one of ${HANDLES.join(', ')} on a "node" target`);
  }
}

function checkLocalized(value, where, errors) {
  if (!isPlainObject(value)) {
    errors.push(`${where} must be an object with ${LANGUAGES.join(' and ')} text`);
    return;
  }
  for (const lang of LANGUAGES) {
    if (!isNonEmptyString(value[lang])) {
      errors.push(`${where}.${lang} must be non-empty text`);
    } else if (
      value[lang].includes('-->') ||
      value[lang].includes('\r') ||
      value[lang].includes('\n')
    ) {
      // WebVTT reserves the cue separator and line breaks in these fields.
      errors.push(`${where}.${lang} must be one line without "-->"`);
    }
  }
  for (const lang of Object.keys(value)) {
    if (!LANGUAGES.includes(lang)) errors.push(`${where}.${lang} is not a caption language`);
  }
}

/** Entries of a sequence or a preparation: each a step without a slot of its own. */
function checkEntries(entries, where, errors, allowed, optionalAllowed) {
  if (!Array.isArray(entries) || entries.length === 0) {
    errors.push(`${where} must be a non-empty list`);
    return;
  }
  entries.forEach((entry, i) => {
    const at = `${where}[${i}]`;
    if (!isPlainObject(entry)) {
      errors.push(`${at} must be an object`);
      return;
    }
    for (const field of SLOT_FIELDS) {
      if (entry[field] !== undefined) errors.push(`${at}.${field} belongs on the enclosing step`);
    }
    checkAction(entry, at, errors, allowed);
    if (entry.optional === undefined) return;
    if (!optionalAllowed || !['click', 'dblclick'].includes(entry.action)) {
      errors.push(`${at}.optional is only for preparation clicks`);
    } else if (entry.optional !== true || entry.target?.point !== undefined) {
      errors.push(`${at}.optional must be true, on an element target`);
    }
  });
}

/** The action-specific fields of a step or of an entry inside one. */
function checkAction(step, where, errors, allowed) {
  if (!allowed.includes(step.action)) {
    errors.push(`${where}.action must be one of ${allowed.join(', ')}`);
    return;
  }
  for (const field of ACTIONS[step.action].required) {
    if (step[field] === undefined) errors.push(`${where}.${field} is required for ${step.action}`);
  }
  for (const field of ['target', 'from', 'to', 'waitFor']) {
    if (step[field] !== undefined) checkTarget(step[field], `${where}.${field}`, errors);
  }
  if (step.waitFor?.point !== undefined) {
    errors.push(`${where}.waitFor must name an element, not a point`);
  }
  if (step.action === 'open' && step.path !== undefined && !isAppPath(step.path)) {
    errors.push(`${where}.path must be an app path starting with "/"`);
  }
  if (step.action === 'type' && step.text !== undefined && !isNonEmptyString(step.text)) {
    errors.push(`${where}.text must be non-empty text`);
  }
  if (step.action === 'press' && step.key !== undefined && !isNonEmptyString(step.key)) {
    errors.push(`${where}.key must be a key name such as "Enter"`);
  }
  if (
    step.action === 'wait' &&
    step.ms !== undefined &&
    !(Number.isInteger(step.ms) && step.ms > 0)
  ) {
    errors.push(`${where}.ms must be a positive integer`);
  }
  if (step.action === 'sequence' && step.steps !== undefined) {
    checkEntries(step.steps, `${where}.steps`, errors, SEQUENCE_ACTIONS, false);
  }
  if (step.prepare !== undefined) {
    if (step.action !== 'open') errors.push(`${where}.prepare is only for open steps`);
    else checkEntries(step.prepare, `${where}.prepare`, errors, PREPARE_ACTIONS, true);
  }
}

/** Cursor and typing time a step needs, as planned; the slot must exceed it. */
export function plannedActionMs(step, scenario = {}) {
  const moveMs = scenario.moveMs ?? DEFAULT_MOVE_MS;
  const typeDelayMs = scenario.typeDelayMs ?? DEFAULT_TYPE_DELAY_MS;
  const sum = (steps) => steps.reduce((total, sub) => total + plannedActionMs(sub, scenario), 0);
  switch (step.action) {
    case 'open':
      // Preparation runs without cursor moves: only its waits take planned time.
      return (step.prepare ?? []).reduce(
        (total, entry) =>
          total + (entry.action === 'wait' ? entry.ms : entry.optional ? OPTIONAL_WAIT_MS : 0),
        0
      );
    case 'click':
      return moveMs + PRESS_MS;
    case 'dblclick':
    case 'move':
      return moveMs;
    case 'wait':
      return step.ms;
    case 'sequence':
      return sum(step.steps);
    case 'type':
      return moveMs + PRESS_MS + step.text.length * typeDelayMs;
    case 'drag':
      return 2 * moveMs;
    default:
      return 0;
  }
}

/**
 * Returns every problem with `scenario` as a readable string; an empty list
 * means the recorder can run it.
 */
export function validateScenario(scenario) {
  const errors = [];
  if (!isPlainObject(scenario)) return ['scenario must be a JSON object'];

  if (!isNonEmptyString(scenario.id) || !ID_PATTERN.test(scenario.id)) {
    errors.push('id must be kebab-case (a-z, 0-9, -)');
  }
  checkLocalized(scenario.title, 'title', errors);
  if (scenario.endCard !== undefined) {
    if (!isPlainObject(scenario.endCard)) errors.push('endCard must be an object');
    else
      for (const line of ['name', 'invitation', 'note'])
        checkLocalized(scenario.endCard[line], `endCard.${line}`, errors);
  }
  if (scenario.demoProfile !== undefined && typeof scenario.demoProfile !== 'boolean')
    errors.push('demoProfile must be a boolean');
  if (scenario.viewport !== undefined) {
    const { width, height } = scenario.viewport ?? {};
    if (width !== VIEWPORT.width || height !== VIEWPORT.height) {
      errors.push(`viewport must be ${VIEWPORT.width}x${VIEWPORT.height}, the story stage size`);
    }
  }
  for (const key of ['seed', 'schema']) {
    if (scenario[key] !== undefined && !isRepoPath(scenario[key], '.json')) {
      errors.push(`${key} must be a repo-relative path to a .json file`);
    }
  }
  if (scenario.demoProfile && (scenario.seed !== undefined || scenario.schema !== undefined)) {
    errors.push('demoProfile already picks the graph and schema; drop it or seed/schema');
  }
  for (const key of ['moveMs', 'typeDelayMs']) {
    if (scenario[key] !== undefined && !(Number.isInteger(scenario[key]) && scenario[key] > 0)) {
      errors.push(`${key} must be a positive integer`);
    }
  }

  if (scenario.chatReplies !== undefined) {
    if (!Array.isArray(scenario.chatReplies) || scenario.chatReplies.length === 0) {
      errors.push('chatReplies must be a non-empty list when present');
    } else {
      scenario.chatReplies.forEach((reply, i) => {
        if (!isPlainObject(reply) || !isNonEmptyString(reply.content)) {
          errors.push(`chatReplies[${i}].content must be non-empty text`);
        }
      });
    }
  }

  if (!Array.isArray(scenario.steps) || scenario.steps.length === 0) {
    errors.push('steps must be a non-empty list');
    return errors;
  }

  const ids = new Set();
  let captions = 0;
  scenario.steps.forEach((step, i) => {
    const where = `steps[${i}]`;
    if (!isPlainObject(step)) {
      errors.push(`${where} must be an object`);
      return;
    }
    if (!isNonEmptyString(step.id) || !ID_PATTERN.test(step.id)) {
      errors.push(`${where}.id must be kebab-case`);
    } else if (ids.has(step.id)) {
      errors.push(`${where}.id "${step.id}" is used twice`);
    } else {
      ids.add(step.id);
    }

    const before = errors.length;
    checkAction(step, where, errors, Object.keys(ACTIONS));

    if (!(Number.isInteger(step.durationMs) && step.durationMs > 0)) {
      errors.push(`${where}.durationMs must be a positive integer`);
    } else if (errors.length === before) {
      const acting =
        step.action === 'sequence'
          ? step.steps.filter((entry) => entry.action !== 'wait').length
          : 1;
      const needed = plannedActionMs(step, scenario) + Math.max(1, acting) * SLOT_HEADROOM_MS;
      if (step.durationMs < needed) {
        errors.push(
          `${where}.durationMs is ${step.durationMs}; this step needs at least ${needed}`
        );
      }
    }
    if (step.slide !== undefined && !isRepoPath(step.slide, '.svg')) {
      errors.push(`${where}.slide must be a repo-relative path to an .svg file`);
    } else if (step.slide !== undefined && step.action === 'open' && i > 0) {
      // The cover that hides a page load is made once, for the first step.
      errors.push(`${where}.slide on an open step is only for the first step`);
    }
    if (step.caption !== undefined) {
      checkLocalized(step.caption, `${where}.caption`, errors);
      captions += 1;
    }
  });

  if (scenario.steps[0]?.action !== 'open') errors.push('the first step must be an "open" step');
  if (captions === 0) errors.push('at least one step needs a caption');
  if (scenario.poster !== undefined && !ids.has(scenario.poster)) {
    errors.push(`poster "${scenario.poster}" is not a step id`);
  }
  return errors;
}

/** Reads and validates a scenario file; throws with every problem listed. */
export function loadScenario(path) {
  let scenario;
  try {
    scenario = JSON.parse(readFileSync(path, 'utf8'));
  } catch (error) {
    throw new Error(`${path}: not readable JSON (${error.message})`);
  }
  const errors = validateScenario(scenario);
  if (errors.length > 0) {
    throw new Error(`${path} is not a valid scenario:\n  - ${errors.join('\n  - ')}`);
  }
  return scenario;
}

/** Planned start and end of every step, in ms from the recording's start. */
export function buildTimeline(scenario) {
  let at = 0;
  return scenario.steps.map((step) => {
    const entry = { step, startMs: at, endMs: at + step.durationMs };
    at = entry.endMs;
    return entry;
  });
}
