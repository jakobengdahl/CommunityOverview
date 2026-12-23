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

export const DEFAULT_MOVE_MS = 700;
export const DEFAULT_TYPE_DELAY_MS = 70;
// What a slot must leave over after its planned cursor and typing time, for
// clicks, page reactions and network round trips on a local server.
const SLOT_HEADROOM_MS = 300;

const ACTIONS = {
  open: { required: ['path'] },
  click: { required: ['target'] },
  move: { required: ['target'] },
  type: { required: ['target', 'text'] },
  press: { required: ['key'] },
  drag: { required: ['from', 'to'] },
  pause: { required: [] },
};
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

/** Cursor and typing time a step needs, as planned; the slot must exceed it. */
export function plannedActionMs(step, scenario = {}) {
  const moveMs = scenario.moveMs ?? DEFAULT_MOVE_MS;
  const typeDelayMs = scenario.typeDelayMs ?? DEFAULT_TYPE_DELAY_MS;
  switch (step.action) {
    case 'click':
    case 'move':
      return moveMs;
    case 'type':
      return moveMs + step.text.length * typeDelayMs;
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
  if (scenario.demoProfile !== undefined && typeof scenario.demoProfile !== 'boolean')
    errors.push('demoProfile must be a boolean');
  if (scenario.viewport !== undefined) {
    const { width, height } = scenario.viewport ?? {};
    if (width !== VIEWPORT.width || height !== VIEWPORT.height) {
      errors.push(`viewport must be ${VIEWPORT.width}x${VIEWPORT.height}, the story stage size`);
    }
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

    const spec = ACTIONS[step.action];
    if (!spec) {
      errors.push(`${where}.action must be one of ${Object.keys(ACTIONS).join(', ')}`);
      return;
    }
    for (const field of spec.required) {
      if (step[field] === undefined)
        errors.push(`${where}.${field} is required for ${step.action}`);
    }
    for (const field of ['target', 'from', 'to', 'waitFor']) {
      if (step[field] !== undefined) checkTarget(step[field], `${where}.${field}`, errors);
    }
    if (step.waitFor?.point !== undefined) {
      errors.push(`${where}.waitFor must name an element, not a point`);
    }
    if (step.action === 'open' && !isAppPath(step.path)) {
      errors.push(`${where}.path must be an app path starting with "/"`);
    }
    if (step.action === 'type' && !isNonEmptyString(step.text)) {
      errors.push(`${where}.text must be non-empty text`);
    }
    if (step.action === 'press' && !isNonEmptyString(step.key)) {
      errors.push(`${where}.key must be a key name such as "Enter"`);
    }
    if (step.caption !== undefined) {
      checkLocalized(step.caption, `${where}.caption`, errors);
      captions += 1;
    }

    if (!(Number.isInteger(step.durationMs) && step.durationMs > 0)) {
      errors.push(`${where}.durationMs must be a positive integer`);
    } else if (spec.required.every((field) => step[field] !== undefined)) {
      const needed = plannedActionMs(step, scenario) + SLOT_HEADROOM_MS;
      if (step.durationMs < needed) {
        errors.push(
          `${where}.durationMs is ${step.durationMs}; this step needs at least ${needed}`
        );
      }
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
