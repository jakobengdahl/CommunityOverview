import { buildTimeline } from './scenario.mjs';

/** Formats ms as a WebVTT timestamp, HH:MM:SS.mmm. */
export function formatTimestamp(ms) {
  const pad = (value, width = 2) => String(value).padStart(width, '0');
  const hours = Math.floor(ms / 3_600_000);
  const minutes = Math.floor((ms % 3_600_000) / 60_000);
  const seconds = Math.floor((ms % 60_000) / 1000);
  return `${pad(hours)}:${pad(minutes)}:${pad(seconds)}.${pad(ms % 1000, 3)}`;
}

/**
 * Caption cues for one language. A caption is shown from its step's start
 * until the next captioned step starts, or the recording ends, so it stays up
 * through the uncaptioned steps that carry out what it announces.
 */
export function buildCues(scenario, lang) {
  const timeline = buildTimeline(scenario);
  const endOfRecording = timeline.at(-1).endMs;
  const captioned = timeline.filter(({ step }) => step.caption);
  return captioned.map(({ step, startMs }, i) => ({
    id: step.id,
    startMs,
    endMs: captioned[i + 1]?.startMs ?? endOfRecording,
    text: step.caption[lang],
  }));
}

// Cue text is markup in WebVTT: a bare "<" opens a tag and "&" an entity.
const escapeCueText = (text) =>
  text.replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' })[c]);

/** The WebVTT caption track for one language. */
export function buildWebVtt(scenario, lang) {
  const blocks = buildCues(scenario, lang).map(
    (cue) =>
      `${cue.id}\n${formatTimestamp(cue.startMs)} --> ${formatTimestamp(cue.endMs)}\n${escapeCueText(cue.text)}`
  );
  return `WEBVTT - ${scenario.title[lang]}\n\n${blocks.join('\n\n')}\n`;
}
