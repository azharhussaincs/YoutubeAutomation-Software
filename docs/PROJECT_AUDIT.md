# Project audit: completeness, model independence and production readiness

Audit date: 2026-11-30. It covers the code as it is on disk after the Phase 3A fixes listed at the end.
Every status below rests on evidence from this repository and this machine, never on a feature merely
having an endpoint or a screen.

**Evidence levels** (the "Evidence" column uses these codes)

| Code | Meaning |
|---|---|
| **C** | Code implemented |
| **T** | Automated tests pass. Tests marked *mocked* use simulated HTTP servers or stub clients |
| **R** | Integration-tested against a **real** provider or tool on this machine |
| **E** | Used end-to-end in a full production workflow (prompt → plan → media → render → QC → export) |

**Statuses**

| Status | Meaning |
|---|---|
| COMPLETE | Implemented and verified working |
| PARTIAL | Implemented, but important parts are missing |
| MOCKED | Real-provider code exists, but output so far is simulated or from the development provider |
| NOT IMPLEMENTED | No meaningful implementation |
| BLOCKED | Cannot be verified because a dependency isn't available |

## 1. Short answers

| Question | Answer |
|---|---|
| Is the project complete? | **No.** The platform (projects, job queue, routing, audit, timeline, render, QC, export, UI) is complete and tested. But apart from the LLM, every media step (images, video clips, voice, music, SFX) is still produced by the **development provider**: no real image, video, voice or music model has generated anything yet. |
| MVP, beta or production-ready? | **A functional beta of the platform, and an MVP of the AI pipeline.** It is not production-ready (see §7). |
| Works with local models? | **Yes for LLMs, verified:** `qwen2.5:7b` via Ollama planned a real project through the Studio gateway. Local image, voice and video servers are supported by adapters but **not verified** (none is installed). |
| Works with cloud API models? | **Adapters exist and are tested against simulated servers only.** No cloud key is configured, so no real cloud inference has run. The registered example OpenAI provider returns a real `401`, which proves the auth-error path and nothing more. |
| Can new providers be added without rewriting the pipeline? | **Yes.** Pipeline handlers call `ctx.ai()` capability helpers (`structured`, `image`, `video`, `speech`, `music`, `sfx`, `embed`, `transcribe`). A new adapter is one module plus one registry entry (worked example in PROVIDERS.md). A test fails if a production model ID appears in source code. |
| Different models per capability? | **Yes.** System defaults plus per-project overrides, per capability, with explicit chains, location constraints and task hints. Verified live: this project pins `llm` to local Qwen while music uses the dev provider. |
| Genuinely implemented providers | See §3. **Real-verified:** Ollama (LLM). **Implemented, mocked-only:** Anthropic, OpenAI and OpenAI-compatible servers (LLM, image, TTS, embeddings, transcription), Ollama embeddings, Studio Video Protocol (HTTP video). **Not implemented:** ComfyUI, Gemini-native, vision, music and SFX models other than dev. |
| Features still on development placeholders | Keyframe images, video clips, narration voice, music, SFX, and therefore every rendered video so far. They are labelled "Development / Test" in the UI and `is_dev=true` in generation records. |
| Complete long-form videos? | **Architecturally yes, not verified.** Planning fans out per chapter and rendering concatenates cached segments. The longest render actually produced is **62 s**. 5, 10, 20 and 30-minute runs have not been executed. |
| YouTube Shorts? | **Partially.** 9:16 projects and a `shorts-1080` profile render correctly (ffprobe: 1080×1920, 30 fps, A/V 62.0 s/62.0 s). There is no Shorts-specific pacing or length rule. |
| Character consistency with real image models? | **Not verified, blocked.** Reference images are uploaded, stored and passed to models that *declare* reference-image support, and character bibles are injected into every prompt. No real reference-capable image model (for example a ComfyUI IP-Adapter workflow) is connected. |
| Verified with real inference | Ollama/Qwen: health check, discovery (including context length), direct inference, and through Studio the creative brief, outline, chapters, characters and environments (§5). Nothing else. |

## 2. Feature completion matrix

| # | Area | Feature | Status | Evidence | Remaining work |
|---|---|---|---|---|---|
| 1 | Platform | FastAPI backend, auth (JWT), owner-scoped projects | COMPLETE | C T R E | — |
| 2 | Platform | Authorization (404 for others' projects, admin-only AI settings) | COMPLETE | C T | — |
| 3 | Platform | Postgres schema + Alembic migrations (upgrade/downgrade) | COMPLETE | C T R | — |
| 4 | Platform | Job queue: DAG, SKIP LOCKED, retries/backoff, reaper, resume, cancel, retry-failed | COMPLETE | C T R E | Distributed rate limits and slots (currently per process) |
| 5 | Platform | React studio UI: dashboard, new project, plan, cast, storyboard, timeline, inspector, production, export | COMPLETE | C T R | UX polish; no in-browser editor for every planning document |
| 6 | AI layer | Provider + model registry (DB), adapter registry with versions | COMPLETE | C T R | — |
| 7 | AI layer | Capability contracts (llm, image, video, tts, music, sfx, embedding, vision, transcription) | COMPLETE | C T | Vision has a contract but no adapter |
| 8 | AI layer | Routing: cloud/local/hybrid/offline, profiles, task hints, per-project/per-capability overrides | COMPLETE | C T R | — |
| 9 | AI layer | Fallback chains (availability errors only, never content errors), recorded | COMPLETE | C T R | — |
| 10 | AI layer | Generation records (provider, adapter version, model, digest, prompts, params, seed, hashes, attempts, routing, usage) and the inspector audit | COMPLETE | C T R | — |
| 11 | AI layer | Offline enforcement (policy + call-time network guard) | COMPLETE | C T(mocked network) R | — |
| 12 | AI layer | Health checks + model discovery | COMPLETE for Ollama · MOCKED for others | C T R(Ollama) | Verify against real OpenAI-compatible servers |
| 13 | AI layer | Secrets: env-variable references only, never returned, never stored in model records | PARTIAL | C T | No way to enter a key in the UI; would need an encrypted secret store (KMS/age/Vault) |
| 14 | AI layer | Resource-aware execution: hardware requirements, local provider slots, worker class limits | PARTIAL | C T | No memory-based admission control or unload orchestration across runtimes |
| 15 | LLM | Ollama (local) | COMPLETE | C T R E(planning) | — |
| 16 | LLM | OpenAI-compatible local servers (llama.cpp, LM Studio, vLLM, LocalAI) | MOCKED | C T(mocked) | Run against one real server |
| 17 | LLM | Anthropic (cloud) | MOCKED | C T(stub) | Needs an API key to verify |
| 18 | LLM | OpenAI / other OpenAI-compatible cloud APIs | MOCKED | C T(mocked) | Needs an API key to verify |
| 19 | LLM | Google Gemini | NOT IMPLEMENTED (native) | — | Use Gemini's OpenAI-compatible endpoint via `openai_compatible` (unverified) or add a native adapter |
| 20 | Image | Text-to-image | MOCKED | C T(mocked) E(dev) | Real model: ComfyUI or an OpenAI-compatible image API |
| 21 | Image | Image-to-image / reference conditioning | MOCKED | C(contract + pipeline wiring) | Needs a reference-capable adapter |
| 22 | Image | ComfyUI adapter | NOT IMPLEMENTED | — | Workflow-template adapter with queue polling (Phase 3B) |
| 23 | Video | Text-/image-to-video via Studio Video Protocol | MOCKED | C T(mocked) E(dev) | Real video server or a cloud video API adapter |
| 24 | Voice | Text-to-speech | MOCKED | C T(mocked) E(dev) | Local TTS (Piper or Kokoro) via an OpenAI-compatible server or a native adapter |
| 25 | Audio | Music | MOCKED (dev only) | C E(dev) | A real music adapter, or licensed library tracks |
| 26 | Audio | SFX | MOCKED (dev only) | C E(dev) | A real SFX adapter or library |
| 27 | Speech | Transcription / word-level alignment | NOT IMPLEMENTED in pipeline | C(adapter, mocked) | Call `transcribe(word_timestamps)` after TTS and store word timings |
| 28 | Vision | Image understanding (asset QC, reference analysis) | NOT IMPLEMENTED | C(contract) | Adapter + pipeline use |
| 29 | Embeddings | Embedding models | PARTIAL | C T R(health/discovery) | The pipeline doesn't use embeddings yet (for example repetition or similarity checks) |
| 30 | Workflow | Concept/brief, outline, chapters, scenes, shots, narration, visual prompts | COMPLETE with real Qwen | C T R E | Quality depends on the model (see §5) |
| 31 | Workflow | Video type (documentary, cartoon, …) | PARTIAL | C | Expressed through visual style + prompt; no explicit "video type" field changing structure |
| 32 | Workflow | Character bibles + reference image upload (magic-byte checked, rights confirmation) | COMPLETE | C T R | — |
| 33 | Workflow | Character consistency in generated images | BLOCKED | C | Needs a reference-capable image model |
| 34 | Workflow | Environment consistency | PARTIAL | C T | Text bibles + continuity notes only; no environment reference images |
| 35 | Workflow | Reusable characters across projects | NOT IMPLEMENTED | — | Characters are project-scoped |
| 36 | Workflow | Shot-level reference selection | PARTIAL | C | Automatic from the shot's characters; no manual per-shot choice |
| 37 | Workflow | Storyboard, timeline, takes, shot/scene regeneration, line editing, versions | COMPLETE | C T R | — |
| 38 | Subtitles | SRT/WebVTT/ASS, burned or sidecar, RTL/CJK, overlap/negative checks | PARTIAL | C T E(dev) | Real narration has no word timings: cues are spread proportionally inside the *measured* line duration, not aligned |
| 39 | Render | FFmpeg assembly, reframe, segment cache, loudness/mix | COMPLETE | C T R E | — |
| 40 | Render | 16:9 and 9:16 output | COMPLETE | ffprobe: 1920×1080@30, 1080×1920@30, A/V lengths equal | — |
| 41 | Render | 1:1, resolution and fps configuration | PARTIAL | C T(profiles) | 1:1 not yet output-verified with ffprobe |
| 42 | QC | Technical QC (timeline, cues, resolution, duration, decode) | COMPLETE | C T R E | — |
| 43 | QC | Content quality / originality checks | PARTIAL | C(prompt rules) | No automated repetition, similarity or factual review; relies on human review |
| 44 | Export | MP4 + subtitle files + metadata download | COMPLETE | C T R E | — |
| 45 | Export | YouTube title, description, tags, chapter timestamps | COMPLETE (via LLM) | C T E(dev LLM) | Pending real-LLM render metadata |
| 46 | Export | Thumbnail | PARTIAL | C | Uses the first keyframe; the generated `thumbnail_prompt` isn't rendered into a dedicated image |
| 47 | Long-form | Chapter fan-out, continuation (`extend`), resume, per-shot retry | PARTIAL | C T | Verified only up to a 62 s render; 5–30 min never executed |
| 48 | Localization | Translate + revoice, visuals reused | PARTIAL | C T E(dev) | Not yet run with a real LLM or TTS |
| 49 | Security | Endpoint validation, admin-only provider config, secret-name allowlist, upload sniffing, storage traversal guard, signed media URLs, rate limits | PARTIAL | C T | No outbound allowlist outside offline mode; see §6 |
| 50 | Ops | Backup and recovery | PARTIAL | Documented (DEPLOYMENT.md) | No backup tooling or restore test |
| 51 | Docs | Architecture, providers, routing, offline, development, API, troubleshooting | COMPLETE | — | Keep this audit current |

## 3. Provider and model-family reality

| Integration | Type | Capabilities | Status |
|---|---|---|---|
| Ollama (any GGUF model: Qwen, Llama, Mistral, Gemma…) | local, native adapter | llm, embedding | **Real-verified** (qwen2.5:7b; discovery found llama3, qwen2.5-coder, nomic-embed-text) |
| llama.cpp server, LM Studio, vLLM, LocalAI, Kokoro-FastAPI, whisper servers | local, `openai_compatible` | llm, image, tts, embedding, transcription (per model, by hints/manual registration) | Implemented, mocked only |
| OpenAI and other OpenAI-compatible clouds (Together, Groq, OpenRouter, Gemini's compat endpoint…) | cloud, `openai_compatible` | same | Implemented, mocked only; real 401 observed |
| Anthropic | cloud, native SDK | llm | Implemented, stub-tested only |
| Studio Video Protocol v1 | any, `http_video` | video | Implemented, mocked only |
| ComfyUI | local | image (txt2img, img2img, references) | Not implemented |
| Development provider | dev | all except vision/transcription | Real code, synthetic output; labelled "Development / Test" |

Model capabilities are separate from provider capabilities. An `openai_compatible` provider can serve any
capability, but each **model** is registered for one capability, by discovery hints or manually. It is
routed only to tasks of that capability, and only when its declared languages, hardware requirements and
location match.

## 4. Can a user make a complete video in the frontend today?

The steps below follow the requested workflow:

| Step | Works? | With what |
|---|---|---|
| 1–7 Project, prompt, style, long-form/Shorts aspect, language, narration/subtitle settings | Yes | UI |
| 8 Character reference upload | Yes | UI (stored; used only by reference-capable models) |
| 9–12 Concept, chapters, scenes, shots | Yes, **real** | Local Qwen (verified) or any registered LLM |
| 13 Visual assets | Placeholder | dev provider |
| 14 Video clips | Placeholder | dev provider |
| 15 Narration | Placeholder | dev tone voice |
| 16 Music and SFX | Placeholder | dev provider |
| 17 Subtitle sync | Estimated timing | proportional within measured line audio |
| 18–21 Timeline, render, QC, export | Yes | FFmpeg, verified |

**Conclusion:** the whole workflow runs end to end. But a finished video today contains real AI *writing*
and placeholder *media*. It isn't publishable.

## 5. Real inference evidence (this machine)

- **Ollama repair.** The 0.30.2 install had only CUDA libraries in `/usr/local/lib/ollama`: no
  `llama-server` and no CPU backends, from an install interrupted on 2026-06-03. The user reinstalled with
  the official script, which gave Ollama 0.40.19 with `llama-server` and `libggml-cpu-*`. All 4 models were kept with the same digests.
- **Direct Qwen inference** (bypassing Studio). The model loaded in 29 s and produced 120 tokens at 3.3 tokens/s.
  JSON matching the requested schema came back with two coherent, relevant items.
- **Through Studio** (project *What Would Happen If the Internet Disappeared for 48 Hours?*). The project
  policy is mode `offline`, with `llm` pinned to `ollama/qwen2.5:7b` and fallback off. Chain preview:
  exactly `[ollama/qwen2.5:7b]`.
  - Brief: 545 → 282 tokens, 184 s, recorded `provider=ollama model=qwen2.5:7b model_version=845dbda0ea48ed74 location=local is_dev=false fell_back=false`.
  - Outline: 1080 → 870 tokens, 376 s. 7 chapters whose durations sum to 60 s, 1 host character, 3 environments.
  - Chapter 1 breakdown: 1620 → 398 tokens, 484 s. One scene ("calm and curious"), 2 shots with
    camera specs (24mm wide static, 50mm pan left) and 2 narration lines. The compiled image prompt
    combined the Qwen-written environment and character bibles ("Ordinary Home … Ella, mid-20s …").
    The keyframes, clips and voice for those shots came from the dev provider, recorded with `is_dev=true`.
    The other 6 chapters were still generating on CPU when this audit was written.
  - Network: the worker log for this run shows generation requests only to `localhost:11434`. The only
    other outbound calls were the worker's periodic health checks of the example `cloud-llm` provider
    (`GET https://api.openai.com/v1/models`). They carry no project data and happen because the
    *system* mode is hybrid; system-wide offline mode skips them.
- **Bug found only by real inference.** Turning the planning schemas into JSON schemas deleted every
  *property* named `title` (it was meant to strip pydantic's `title` annotations). Grammar-constrained
  decoding then made the required `title` field impossible to produce, and the outline failed on every
  attempt. Fixed in `app/providers/http.py`, with a regression test over all planning schemas. Mocked
  tests couldn't catch it, because the mock server ignores the schema.
- **Quality observation.** Qwen 7B wrote "Hour 1–5" chapter labels for a 48-hour scenario. The output is
  coherent but needs human review; a larger model gives better structure.

## 6. Security and reliability findings

| Finding | Severity | Status |
|---|---|---|
| Ollama listens on `0.0.0.0:11434` (systemd `override.conf`) without authentication. Anyone on the LAN can use or pull models. | Medium (host configuration) | **Not changed.** It's a system service setting and your decision. Set `OLLAMA_HOST=127.0.0.1:11434` unless LAN access is intended. |
| An admin can point a provider at any URL and reference any `*_API_KEY` variable, so a malicious admin could send a key to an arbitrary host. | Low (admin-only) | By design; document admin trust. Option: per-secret host allowlist. |
| Outside offline mode, provider health checks contact cloud endpoints (no project data is sent). | Info | Documented in OFFLINE_MODE.md. |
| Planning prompts and outputs are stored in generation records (needed for reproducibility). | Info | Records are project-scoped; deleting a project deletes them. |
| Rate limiter and provider slots are in-process. | Medium for multi-instance deployments | Needs Redis or a Postgres-based limiter before horizontal scaling. |
| Backups documented but not automated or restore-tested. | Medium | Add `pg_dump` + storage snapshot tooling and a restore drill. |
| Uploads: magic-byte sniffing, size limit, rights confirmation. Storage: path-traversal guard. Media: signed expiring URLs. | — | Verified by tests. |

## 7. What must be done before calling it production-ready

1. **Real media providers:** at least one real image model (ComfyUI, Phase 3B), one real TTS (Piper or
   Kokoro), and a real video path (image-to-video server or cloud API). Verify each end to end.
2. **Word-level alignment:** transcription of the generated narration, with stored word timings, so
   subtitles are aligned rather than estimated.
3. **Long-form verification:** actually produce and QC 5, 10 and 30-minute videos. Measure queue
   throughput, storage use and render time.
4. **Character consistency:** a reference-conditioned image workflow, measured across scenes.
5. **Cloud verification:** run at least one cloud LLM with a real key. Record costs from real usage.
6. **Operations:** automated backups with a tested restore, monitoring and alerting, multi-instance-safe
   rate limits and provider slots, deployment hardening (TLS, secrets manager).
7. **Content quality:** automated repetition and similarity checks (embeddings are available), and a
   required human review step before export.

## 8. Completion estimate and how it is calculated

Each of the 51 matrix rows above is scored: COMPLETE = 1, PARTIAL = 0.5, MOCKED = 0.25 (code and mocked
tests exist; real-provider verification is outstanding), BLOCKED or NOT IMPLEMENTED = 0. A row with a
mixed status, such as row 12, counts as PARTIAL. All rows weigh the same. The score is a rough guide to
how much of the *requested scope* is done and verified. It doesn't measure effort remaining: the
missing real-media work is the largest part of what is left.

Result: 21 COMPLETE, 15 PARTIAL, 9 MOCKED, 1 BLOCKED, 5 NOT IMPLEMENTED, which gives 30.75 / 51 = **about 60%**.

Read it as: the platform and orchestration layers are close to done, the AI writing works with a real
local model, and real media generation, which is what makes the videos publishable, is mostly ahead.
Counting only the rows that touch AI media (20–29 and 33), the score is 2.0 / 11 (about 18%).
