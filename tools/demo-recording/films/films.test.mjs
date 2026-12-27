// covers: tools/demo-recording/films/films.mjs
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  cutsFromSilences,
  cutsFromStarts,
  narrationText,
  films,
  neededSeconds,
  plan,
  plausibleCuts,
  scenarioFor,
  sentencesOf,
  startsFromAlignment,
} from './films.mjs';

test('every film scenario has one captioned step per narration sentence in both languages', () => {
  for (const film of films()) {
    const scenario = scenarioFor(film);
    for (const lang of ['en', 'sv']) {
      const sentences = sentencesOf(scenario, lang);
      assert.equal(sentences.length, scenario.steps.length, `${film} ${lang}`);
      // record.mjs splits narration text at . ! ? before whitespace; one line must stay one sentence.
      for (const s of sentences)
        assert.equal(s.trim().match(/[\s\S]+?(?:[.!?]+(?=\s|$)|$)/gu).length, 1, s);
    }
  }
});

test('a sentence shorter than its screen action gets the action time, a longer one keeps its own', () => {
  const timing = plan([2, 6], [4, 3]);
  assert.deepEqual(timing.slots, [4, 6]);
  assert.deepEqual(timing.starts, [0, 4]);
  assert.ok(timing.total > 10);
  assert.ok(neededSeconds(scenarioFor('intro')).every((s) => s > 0));
});

test('sentence cuts come from the longest inner pauses, never from leading or trailing silence', () => {
  const silences = [
    { start: 0, end: 0.4 },
    { start: 3, end: 4 },
    { start: 5, end: 5.3 },
    { start: 8, end: 9 },
    { start: 11, end: 12 },
  ];
  assert.deepEqual(cutsFromSilences(silences, 3, 12), [0, 3.5, 8.5, 12]);
  // A pause inside a sentence nearly as long as the breaks makes them indistinguishable.
  assert.equal(cutsFromSilences([...silences, { start: 6, end: 6.95 }], 3, 12), null);
  assert.equal(cutsFromSilences(silences, 5, 12), null);
});

test('cuts that give one sentence far too much or too little time are rejected', () => {
  const sentences = ['Short one.', 'Another short one.', 'A third short one.'];
  assert.equal(plausibleCuts([0, 2, 5.5, 9], sentences), true);
  assert.equal(plausibleCuts([0, 6, 7, 9], sentences), false);
});

test('measured sentence starts give cuts just before each sentence, and bad starts are refused', () => {
  assert.deepEqual(cutsFromStarts([0, 3, 7], 3, 10), [0, 2.85, 6.85, 10]);
  assert.throws(() => cutsFromStarts([0, 7, 3], 3, 10));
  assert.throws(() => cutsFromStarts([0, 3], 3, 10));
});

test('ElevenLabs character alignment gives each sentence the start time of its first character', () => {
  const sentences = ['One.', 'Two.'];
  const text = narrationText(sentences);
  const times = [...text].map((_, i) => i / 10);
  assert.deepEqual(startsFromAlignment(sentences, { character_start_times_seconds: times }), [
    0,
    text.indexOf('Two.') / 10,
  ]);
});
