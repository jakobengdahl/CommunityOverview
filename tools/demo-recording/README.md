# Demo recording

Scripted, repeatable screen recordings of the web app. Each demo is a scenario
file; the recorder starts the app locally on a synthetic demo graph, plays the
scenario in Chromium through Playwright, and writes a video plus caption
tracks generated from the same file. A second take of an unchanged scenario
gives the same video length and caption timings.

This is developer tooling. It is not part of the app runtime, runs in no CI
job, and adds no dependency: it uses the Playwright that the web workspace
already has for its e2e specs.

## Outputs

For a scenario `<id>`, under `tools/demo-recording/out/<id>/` (git-ignored):

| File                         | What                                                                                     |
| ---------------------------- | ---------------------------------------------------------------------------------------- |
| `<id>.webm`                  | The recording (VP9), 1600x900, the story stage size; 1920x1080 with `--scale 1.2`        |
| `<id>.mp4`                   | H.264 video, with narration when supplied, only when an ffmpeg with libx264 is available |
| `<id>.poster.png`            | Poster frame, captured at the end of the scenario's `poster` step (else the last step)   |
| `<id>.en.vtt`, `<id>.sv.vtt` | WebVTT captions, generated from the scenario's captions                                  |

## Running

Prerequisites: the repo's Python backend requirements and `npm ci` at the repo
root, plus Chromium for Playwright (`cd frontend/web && npx playwright install
chromium`), the same setup the e2e specs need.

```bash
node tools/demo-recording/record.mjs                    # every scenario
node tools/demo-recording/record.mjs create-and-connect # one, by id or by path
node tools/demo-recording/record.mjs --captions-only    # captions only; no browser or servers
node tools/demo-recording/record.mjs --out /tmp/demos   # elsewhere than out/
```

Options for a run:

| Option                 | Does                                                                                      |
| ---------------------- | ----------------------------------------------------------------------------------------- |
| `--scale N`            | Renders at N device pixels per CSS pixel, 1-4 (default 1); `1.2` records a true 1920x1080 |
| `--crf N`              | The MP4's libx264 quality, 0-51 (default 20); lower is sharper and larger                 |
| `--tolerance-ms MS`    | How far a step may overrun its slot before the take is refused (default 250)              |
| `--seed GRAPH.json`    | Records every scenario of the run on a copy of this graph instead of its own              |
| `--schema SCHEMA.json` | Runs the backend on a copy of this schema instead of the scenario's or the profile's      |

`--scale` keeps the 1600x900 layout, so scenario points and slots are
unchanged; only the frame gets more pixels. It must give even whole-pixel
sizes (1.2 or 1.5, not 1.25). The poster frame is scaled the same way.
Raising `--tolerance-ms` lets a slower machine finish a take, at the cost of
captions that may lag the video by up to that much; prefer raising the slow
step's `durationMs`. Every option is checked before servers start, so a bad
value costs no take.

Each scenario gets a fresh backend on a temporary copy of its graph, so no
recording sees what an earlier take created. The graph is, in order of
precedence: the run's `--seed`, the scenario's `seed`, `config/demo/graph.json`
for `demoProfile` scenarios, else `seed/demo-graph.json`. The schema likewise
comes from `--schema`, the scenario's `schema`, or the profile (`demo` for
`demoProfile` scenarios, else `default`); a given schema is copied into the
take's temporary directory, so schema edits made during a take never reach
the source file. A graph or schema kept outside the repo (one that may not be
published) is passed with `--seed` / `--schema` rather than named in a
scenario file; a missing file stops the run before anything is recorded. A
version saved with `scripts/demo_graph.py` can be recorded the same way; see
[docs/DEMO_GRAPHS.md](../../docs/DEMO_GRAPHS.md#recording-a-version). The backend inherits only process basics (`PATH`, `HOME`,
locale, virtualenv) from the shell, does not load a `.env`, and has its
storage, state databases, agents, integrations, functions, auth and LLM
settings set explicitly, so neither the shell nor a repo-root `.env` can point
a recording at real data, state, a key or a configured integration.

A take is all or nothing: the scenario's earlier outputs are removed before it
starts, captions are written only once the video is done, and a failed take
removes what it wrote, so a scenario directory never mixes takes.
`--captions-only` counts as a take without video: it removes the scenario's
earlier video and poster, which were timed by the steps as they were then.

The demo servers use ports 8790 (backend) and 5190 (web), not the dev
defaults, so a dev server can keep running; set `DEMO_BACKEND_PORT` /
`DEMO_WEB_PORT` to move them. The recorder refuses to start on a port that is
already taken rather than record whatever another server holds. Server logs go
to `backend.log` and `web.log` in the run's temporary directory, named in any
startup error; `DEMO_VERBOSE=1` also prints each step's spare time.

### Narration and MP4

Supply a pre-generated MP3 and its exact script for a single scenario:

```bash
node tools/demo-recording/record.mjs nature-register \
  --audio /path/to/narration.mp3 --text tools/demo-recording/examples/nature-register.en.txt \
  --timings /path/to/sentence-starts.json
```

`--timings` is optional. It is a JSON object mapping every zero-based sentence
index to its start in seconds, for example `{"0": 0, "1": 7.2, "2": 12.1}`.
Values must be strictly increasing and shorter than the MP3; the first must
be zero. Without it, sentence starts are estimated by distributing the audio
length in proportion to each sentence's character count. Sentences end at
`.`, `!`, or `?` followed by whitespace or the end of the file; avoid
abbreviations and decimal punctuation followed by whitespace. For precise
alignment use a timing file measured from the actual recording.

Each step in a narrated plan has a strictly increasing `sentenceIndex`,
starting at 0. Its action begins at that sentence's start, and its slot ends at
the next step's sentence start (or the audio end). Existing `durationMs` values
remain the silent plan's target times; narration replaces them for that take.
The recorder rejects a slot too short for the action. When one sentence
shows several actions, make them one `sequence` step (below), which takes one
`sentenceIndex` and one slot. Captions follow the
aligned slots, and ffmpeg freezes the last frame or trims the video to the
narration duration. The recording is silent; the supplied narration is its
MP4 audio track. Narration generation is external to this tool.

`nature-register` is a small example using the fictional `config/demo` nature
trust graph and schema. Its script is an example only; supply an MP3 spoken
from that text. Each recording still uses a fresh graph copy.

The reference toolchain is **FFmpeg 7.1.1** with libx264 and AAC, including
its matching ffprobe. Install that version to reproduce the command; other
versions are not pinned or checked by the recorder. Set `FFMPEG` and
`FFPROBE` to binary paths if needed. ffprobe reads the MP3 duration before
recording. If narration is requested and ffmpeg is unavailable or lacks
libx264, or ffprobe cannot read the file, the run fails before recording.
Without narration, a missing ffmpeg only skips the MP4.

Playwright's bundled ffmpeg cannot encode H.264, so the mp4 needs a system
ffmpeg built with libx264 (`apt install ffmpeg`, `brew install ffmpeg`). The
recorder looks for `ffmpeg` on `PATH`, or the binary `FFMPEG` names, and skips
the mp4 with a notice when there is none. To convert a WebM later:

```bash
ffmpeg -i tools/demo-recording/out/<id>/<id>.webm -c:v libx264 -crf 20 -pix_fmt yuv420p \
  -r 25 -movflags +faststart tools/demo-recording/out/<id>/<id>.mp4
```

## How timing stays deterministic

- Every step has a fixed slot, `durationMs`. A step starts on its planned time;
  when its action finishes early the recorder waits out the slot, and when it
  runs more than 250 ms over (`--tolerance-ms`), the recording is refused with
  the step named, since the captions would no longer match. Raise that step's
  `durationMs`.
- The timeline starts on the first video frame (a title card), so video time
  and caption time share a zero. That frame is observed with a small
  screencast of the recorder's own, within a frame of the video's start.
- Cursor moves (`moveMs`, default 700) and typing (`typeDelayMs` per key,
  default 70) are scheduled against the clock rather than counted in events,
  so a slow machine gives a choppier cursor but not a longer move.
- Before recording, an unrecorded page load warms Vite's module cache; the
  `open` step then waits for the network to go idle.
- The page clock is fixed, so timestamps in the UI read the same in every take.
- Validation checks each slot is long enough for its planned cursor, click and
  typing time plus some headroom; a `sequence` gets that headroom once per
  entry other than `wait`, as the same steps would standalone.

## Scenario files

One JSON file per demo in `scenarios/`, named `<id>.json`.

```json
{
  "id": "create-and-connect",
  "title": { "en": "Create a node and connect it", "sv": "Skapa en nod och koppla den" },
  "viewport": { "width": 1600, "height": 900 },
  "poster": "connected",
  "steps": [
    {
      "id": "open",
      "action": "open",
      "path": "/",
      "waitFor": { "selector": ".react-flow" },
      "durationMs": 6000,
      "caption": { "en": "…", "sv": "…" }
    }
  ]
}
```

Top level: `id` (kebab-case, matching the file name), `title` in `en` and
`sv`, optional `viewport` (only 1600x900 is accepted), optional `poster` (a
step id), optional `moveMs` / `typeDelayMs`, optional `chatReplies` (below), optional `demoProfile` (use the fictional `config/demo` graph and schema),
optional `seed` and `schema` (repo-relative `.json` paths for the take's graph
and schema; not together with `demoProfile`), and `steps`. The first step must
be `open`.

Every step has an `id`, an `action` and a `durationMs`, and may have a
`caption` and a `waitFor` target that must be visible before the step's slot
ends.

| Action     | Fields           | Does                                                                    |
| ---------- | ---------------- | ----------------------------------------------------------------------- |
| `open`     | `path`           | Loads an app path, waits for the network to go idle, runs any `prepare` |
| `click`    | `target`         | Moves the cursor to the target's centre and clicks                      |
| `dblclick` | `target`         | Moves the cursor to the target's centre and double-clicks               |
| `type`     | `target`, `text` | Clicks the target, then types `text` key by key                         |
| `press`    | `key`            | Presses a key, such as `Enter`                                          |
| `drag`     | `from`, `to`     | Presses at `from`, moves to `to`, releases                              |
| `move`     | `target`         | Moves the cursor, e.g. off the canvas before a poster frame             |
| `wait`     | `ms`             | Waits `ms` milliseconds, e.g. between the actions of a `sequence`       |
| `sequence` | `steps`          | Runs several actions one after another within this step's one slot      |
| `pause`    |                  | Nothing; holds the frame for the slot                                   |

A target is exactly one of:

- `{ "selector": "<css>" }`: the first match;
- `{ "node": "<name>" }`: the canvas node whose text contains the name, with
  an optional `"handle": "source"` or `"target"` for its connection handles;
- `{ "point": { "x": 800, "y": 450 } }`: a viewport point (not valid for `waitFor`).

### Sequences

A `sequence` step's `steps` are actions without slots of their own: each has
an `action`, that action's fields and an optional `waitFor`, but no `id`,
`durationMs`, `caption` or `sentenceIndex`, which belong to the sequence.
They may be `click`, `dblclick`, `move`, `type`, `press`, `drag` and `wait`.
The slot must cover their planned cursor, typing and wait time together.

```json
{
  "id": "describe",
  "action": "sequence",
  "steps": [
    { "action": "click", "target": { "selector": ".node-optional-fields > summary" } },
    { "action": "type", "target": { "selector": "#create-description" }, "text": "…" }
  ],
  "durationMs": 5200
}
```

### Preparing the view behind the title card

Any step but a later `open` may carry `slide`, a repo-relative `.svg` shown full screen over the
app, for what a sentence says that the app cannot show. It fades in when the
step starts and stays until a step without that slide; steps under it still
run, unseen, so they can set up the view that follows. On the first step it
replaces the title card. The films' slides, in `slides/`, carry no words
other than a name, so both languages share them.

An `open` step may carry `prepare`: actions run right after the page loads,
directly and without cursor animation, while the scenario's title card stays
over the app (and the cursor overlay is hidden). The video goes from the
title card straight to the prepared view, for example with panels folded
away or a card already open, without showing the clicks that led there.
Entries are written like sequence entries and may be `click`, `dblclick`,
`press` and `wait`. A `click` or `dblclick` on an element may add `"optional": true` to be
skipped when its target has not appeared within 1.5 s, for something that only
sometimes shows. Preparation runs inside the `open` step's slot, which must
cover its waits, including 1.5 s for each optional entry.

```json
{
  "id": "open",
  "action": "open",
  "path": "/",
  "prepare": [
    { "action": "click", "target": { "selector": ".floating-toolbar-fold" } },
    { "action": "click", "target": { "selector": ".chat-collapse-button" } },
    { "action": "wait", "ms": 300 }
  ],
  "durationMs": 6000,
  "caption": { "en": "…", "sv": "…" }
}
```

### Captions

A step's `caption` needs one line of text in both `en` and `sv`. It is shown
from that step's start until the next captioned step starts, or the recording
ends, so uncaptioned steps that carry out what a caption announces keep it on
screen. A line break (`\n` or `\r`) or `-->` is refused; `<`, `>` and `&`
are written escaped, so they show as typed.

### The stubbed assistant

Every `POST /ui/chat/stream` is intercepted in the browser. A scenario with
`chatReplies` receives them in order (the last reply repeats); without replies,
the request is blocked. Browser requests to external hosts are also blocked,
so no API key is needed and nothing reaches a model provider. A reply has `content` (Markdown) and may
carry `toolUsed` and a `toolResult`; a `toolResult` with `"action":
"add_to_visualization"` puts its `nodes` and `edges` on the canvas, as a real
search would. Use the seed graph's ids there, so the nodes behave like stored
ones once on the canvas. The backend is given a placeholder key only so the
chat panel mounts.

## Adding a scenario

1. Copy one of the files in `scenarios/` to `scenarios/<new-id>.json` and set
   its `id` to `<new-id>`.
2. Write the steps against the demo graph in `seed/demo-graph.json`; extend
   the seed if the demo needs more, keeping every name and description
   fictional. Selectors are the ones the e2e specs use
   (`frontend/web/tests/e2e/`), which is the best guide to what is stable.
3. Give each step that starts something new to look at a caption in both
   languages.
4. Run `npm run test:demo-recording` (from the repo root), which validates
   every scenario file and its captions, then record with
   `DEMO_VERBOSE=1 node tools/demo-recording/record.mjs <new-id>` and tune the
   slots: keep each step's spare time at a few hundred ms or more, so a take
   on a slower machine still fits.

## Product explainer films

`films/films.mjs` turns the `film-*` scenarios into finished explainer films,
one per language. Each film scenario has one step per narration sentence,
with that sentence as the step's caption, so the captions are the narration.
They record on `seed/shoreline-films.json`: the fictional nature trust
register of `config/demo` plus the network, lesson and investment the film
scripts name, and another member's shared experience of keeping volunteers
with its steps as tasks (`Initiative` nodes with the subtype `Task`), in one
graph. The overview each film starts from is put on the
canvas through the stubbed assistant, out of sight behind the title card or a
slide.

```bash
node tools/demo-recording/films/films.mjs sheet all                  # timing sheets from estimated narration
node tools/demo-recording/films/films.mjs render intro sv            # silent film timed to the estimate
node tools/demo-recording/films/films.mjs text intro sv              # the exact text to narrate
node tools/demo-recording/films/films.mjs render intro sv --audio narration.mp3 [--timings starts.json]
ELEVENLABS_API_KEY=... node tools/demo-recording/films/films.mjs voice intro sv   # generate, then render
```

A film scenario may carry `endCard` with `name`, `invitation` and `note` in
both languages; the finished film fades into it after the last sentence. It
has no narration, so it can change without a new voice take.

The narration text separates sentences with ElevenLabs break tags. With
`--audio`, sentence boundaries come from `--timings` (a JSON array of
sentence starts in seconds, such as word timestamps give) or else from the
longest pauses, checked against each sentence's length; `voice` uses the
character timestamps ElevenLabs returns with the audio. Wherever a sentence
is shorter than what its step needs on screen, the tool adds
silence after it, so the recording follows the voice without rushing an
action. Per film and language it writes, under `--dest` (default
`out/films/`): the mp4 with the narration, a copy with captions burned in,
the WebVTT track, the narration as muxed, a timing sheet (`.timing.md` and
`.timing.json`) and four still frames. Voices are George (English) and Malin
(Swedish) on `eleven_multilingual_v2`; the key comes only from the
environment.

## Recording the MCP / Claude side manually

A demo of Claude (or another MCP client) working on the graph involves an
external app the recorder cannot drive. Record it by hand against the same
demo graph:

1. Start the demo stack and leave it running:

   ```bash
   node tools/demo-recording/record.mjs --serve
   ```

   `--seed` and `--schema` work here too. It prints the web app URL and the MCP endpoint
   (`http://127.0.0.1:8790/mcp`, with auth off), and discards the demo graph
   on Ctrl-C. The in-app assistant has only a placeholder key here, so leave
   it out of these takes.

2. Connect the client to the MCP endpoint, e.g. for Claude Code:

   ```bash
   claude mcp add --transport http communityoverview-demo http://127.0.0.1:8790/mcp
   ```

   Remove it again afterwards with `claude mcp remove communityoverview-demo`.

3. Set the window being recorded to 1600x900, or crop to it, so the take
   matches the scripted ones. Hide notifications, use a clean profile with no
   other servers or history in view, and show only the demo graph.

4. Record with the OS screen recorder or OBS, write the prompt in advance,
   and open the web app beside the client if the take should show the graph
   changing. Captions for a manual take are written by hand as WebVTT
   (`<id>.en.vtt` and `<id>.sv.vtt`), timed against the recording.

## Layout

| Path                    | What                                                                                                   |
| ----------------------- | ------------------------------------------------------------------------------------------------------ |
| `record.mjs`            | CLI                                                                                                    |
| `lib/scenario.mjs`      | Scenario validation and the planned timeline                                                           |
| `lib/captions.mjs`      | WebVTT generation                                                                                      |
| `lib/voiceover.mjs`     | Sentence timing, audio duration and ffmpeg arguments                                                   |
| `slides/`               | Illustrations for scenario steps                                                                       |
| `examples/`             | Narration text for the sample plan                                                                     |
| `lib/outputs.mjs`       | Output paths, and writing a take's files all or nothing                                                |
| `lib/runner.mjs`        | Plays a scenario in Chromium and records it                                                            |
| `lib/cursor.mjs`        | The cursor overlay drawn into the page                                                                 |
| `lib/servers.mjs`       | Starts the backend and web dev server on the demo graph                                                |
| `vite.demo.config.mjs`  | The web app's Vite config, proxying to the demo backend                                                |
| `scenarios/`            | One file per demo                                                                                      |
| `seed/demo-graph.json`  | The synthetic demo graph                                                                               |
| `lib/scenario.test.mjs` | Scenario, caption, output and backend-env tests (`npm run test:demo-recording`; no browser, not in CI) |
