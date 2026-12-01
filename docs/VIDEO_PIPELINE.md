# Video pipeline

All work runs as rows in `generation_jobs`, executed by workers. Each stage is idempotent and keyed
by an **input hash**: if the inputs of an artifact haven't changed, the stored result is reused.
This one mechanism provides resume, partial regeneration and caching.

## Job graph for one production run

```
plan.brief ──▶ plan.outline ──┬──▶ plan.chapter[1..N] ──▶ per shot: shot.voice ─┐
                              │                                    shot.keyframe ┴─▶ shot.clip
                              └──▶ audio.music
pipeline.finalize  (depends on outline, music, and — added dynamically — every chapter and clip job)
   └──▶ for each requested render: render.assemble ──▶ render.qc ──▶ render.metadata
```

The DAG grows as planning reveals the work. `plan.outline` adds each chapter job as a dependency of
`pipeline.finalize`, and `plan.chapter` adds each shot's clip job. This is race-free because
`finalize` already depends on the job that extends it, so it cannot start early.

| Job kind | Resource class | What it does |
|---|---|---|
| `plan.brief` | llm | Creative brief from all prompts (kept if the user edited it) |
| `plan.outline` | llm | Chapters with durations that sum to the target; character and environment bibles; music moods |
| `plan.chapter` | llm | Scenes → shots: action, camera, characters, narration/dialogue lines, SFX, transition |
| `shot.voice` | tts | Synthesizes each line, **measures** the audio, stores word timings |
| `shot.keyframe` | image | Compiles the shot prompt from the bibles, generates a keyframe, creates a new take |
| `shot.clip` | video | Animates the keyframe for `max(planned, voice span)` seconds; probes the result |
| `audio.music` | cpu | Music beds per mood (generated or library) |
| `pipeline.finalize` | cpu | Checks every shot has a take, marks the project ready, queues renders |
| `localize.translate` | llm | Translates lines into a language; queues voice jobs; visuals are reused |
| `render.assemble` | cpu | Builds one (language, format) MP4 |
| `render.qc` | cpu | Validates the MP4; the render is `completed` only if QC passes |
| `render.metadata` | llm | YouTube title, description, tags and chapters from **real** timestamps |

## Long videos

* The outline assigns chapter budgets. Each chapter is planned in its own LLM call with the brief,
  the whole outline and the bibles as context, so a 60-minute script never has to fit in one response.
* Shots are 2 s to `max_shot_s` (default 6 s, capped by the video provider's `max_clip_seconds`).
* The timeline is computed from **measured** durations. Shot duration is
  `max(clip duration, lead-in + Σ line durations + gaps + tail)`, so narration is never cut.
* Rendering normalizes each shot into a cached segment keyed by (clip hash, format, duration, fit).
  A re-render after changing one shot re-encodes only that segment, then concatenates and encodes.

## Timing and subtitles

* Line offsets inside a shot: 0.25 s lead-in, 0.2 s gaps, 0.35 s tail (`services/timeline.py`).
* Cues come from the resolved timeline. With word timings from the TTS provider, cues follow the
  words. Otherwise text is split at sentences and word boundaries (≤ 84 characters) and
  distributed by character count **inside the measured bounds of that line**.
* SRT and VTT files are saved as assets. Burned subtitles use ASS (font per language, RTL embedding
  for Arabic, Urdu and Persian) rendered by libass. Size and margins scale with the frame, larger for vertical video.

## Rendering

1. **Video**: each shot is reframed to the target format. `blur` (default) fits the frame and fills
   the rest with a blurred copy, `crop` center-crops, `pad` letterboxes. Shots are extended by holding the last
   frame and trimmed to the exact duration, then losslessly concatenated.
2. **Voice**: one PCM segment per shot with lines placed at sample-accurate offsets, then concatenated.
3. **Mix**: the music bus is ducked under the voice with `sidechaincompress`; SFX are added at shot starts;
   `loudnorm` targets −14 LUFS integrated and −1 dBTP.
4. **Encode**: H.264 High (or H.265), yuv420p, AAC 48 kHz, `+faststart`, with optional burned subtitles.

Transitions supported today: `cut`, `fade_from_black` (0.8 s) and `crossfade`, which is approximated
as a short fade-in. True overlapping crossfades (`xfade`) are planned.

## Quality control (`media/qc.py`)

Errors fail the render; warnings are reported:

* timeline: non-empty, positive durations, every shot has media, no overlaps (gaps are a warning)
* subtitles: inside the duration, monotonic, no empty cues
* output: MP4 container, video and audio streams, codec, resolution, fps, `yuv420p`, aspect ratio,
  AAC, 48 kHz, duration within 0.25 s (or 0.5 %) of the timeline
* full decode of the file (first 20 s only for videos over 30 minutes)

## Resume and failure recovery

* A failed job fails only itself. Its descendants become `blocked`; completed work is never redone.
* Retrying a job (`POST /jobs/{id}/retry` or **Retry failed**) re-queues it and un-blocks everything downstream.
* Worker crash: heartbeats every 10 s. A reaper returns jobs with stale heartbeats to the queue as a failed attempt.
* Retries use exponential backoff with jitter. `NonRetryableError`, validation errors and
  provider errors marked non-retryable fail immediately.

## Regeneration and versions

* **Regenerate shot** forces a new take (keyframe and clip) and, optionally, new voice. Old takes are kept.
  Use *select take* to switch back.
* **Regenerate scene** does the same for every shot in a scene.
* Editing a line changes its input hash, so the next voice job re-synthesizes only that line.
* **Versions** snapshot the structure: chapter, scene and shot order, the selected take per shot, and line
  text and audio. Revert restores the snapshot (after saving the current state); media is never deleted.

## Multilingual

`POST /localize {language}` translates every line in batches of 60, creates `script_lines` for that
language, and voices them. Renders in that language reuse all visual takes and music.
