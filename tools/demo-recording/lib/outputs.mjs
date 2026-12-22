import { mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { buildWebVtt } from './captions.mjs';
import { LANGUAGES } from './scenario.mjs';

/** The files one scenario's take writes, in `<outDir>/<id>/`. */
export function scenarioOutputs(outDir, scenario) {
  const dir = join(outDir, scenario.id);
  mkdirSync(dir, { recursive: true });
  return {
    dir,
    webm: join(dir, `${scenario.id}.webm`),
    mp4: join(dir, `${scenario.id}.mp4`),
    poster: join(dir, `${scenario.id}.poster.png`),
    captions: (lang) => join(dir, `${scenario.id}.${lang}.vtt`),
  };
}

export function writeCaptions(scenario, outputs) {
  for (const lang of LANGUAGES) writeFileSync(outputs.captions(lang), buildWebVtt(scenario, lang));
}

/**
 * Runs `record` and writes the captions after it. An earlier take's files are
 * removed first and a failed take's partial files after, so the directory
 * never holds captions, video and poster from different takes.
 */
export async function writeTake(scenario, outputs, record) {
  const files = [outputs.webm, outputs.mp4, outputs.poster, ...LANGUAGES.map(outputs.captions)];
  const removeAll = () => files.forEach((file) => rmSync(file, { force: true }));
  removeAll();
  try {
    await record();
    writeCaptions(scenario, outputs);
  } catch (error) {
    removeAll();
    throw error;
  }
}
