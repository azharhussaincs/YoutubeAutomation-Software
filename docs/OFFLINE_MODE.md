# Offline, local and hybrid modes

## Offline mode

Turn it on in **Settings → AI providers → AI mode → Offline**, or set `AI_MODE=offline` in `.env`
(environment values win and lock the UI control).

While it is on:

1. **Routing** removes every cloud model. The UI shows each capability's chain using local models
   only, or "Unavailable offline: no local model".
2. **Call-time enforcement.** Before any request, the gateway refuses providers whose location is
   cloud **or whose endpoint is not on loopback or a private network**, even if they were registered
   as "local". The check resolves the host name, so a public DNS name that happens to be labelled
   local is still blocked.
3. **No silent cloud fallback.** If a capability has no local model, jobs fail immediately (not
   retried) with a clear message, for example
   `OFFLINE MODE - No usable llm model under the current policy … anthropic/<model>: offline mode: cloud providers not allowed`.
4. **No background calls.** Health checks and model discovery skip cloud providers.
5. **UI.** A red **OFFLINE MODE** banner lists the available local models.

A project can be **more** restrictive (profile *Offline* or *Local*) but can never escape a
system-wide offline mode.

The development provider is in-process (FFmpeg). It makes no network calls, so it stays available
offline unless *Development providers* is disabled. Its output is labelled *Development / Test* everywhere.

## What counts as local

A provider is **local** when its endpoint is `localhost`/loopback, an RFC 1918 or link-local address,
a single-label host (for example a docker-compose service name), or a `.local`/`.lan`/`.internal` name,
or resolves only to such addresses. Anything else is **cloud**. The registry classifies this
automatically and refuses to register an external endpoint as local.

## Local runtimes

### Ollama

```bash
ollama pull qwen2.5:7b          # or any model
```

```
OLLAMA_BASE_URL=http://localhost:11434
LLM_PROVIDER=ollama             # optional: pin as the default LLM
LLM_MODEL=qwen2.5:7b
```

Or **Settings → Add provider → Ollama**, then **Discover models**. Structured output uses Ollama's
JSON-schema `format`, with one automatic repair round if a small model returns invalid JSON. The model
digest is recorded as `model_version`.

**Context size.** Ollama's own default context is only 4096 tokens, too small for planning prompts.
Discovery reads each model's real context length (`/api/show`) into `context_window`. The adapter then
requests `num_ctx = min(context_window, max_num_ctx)`, with `max_num_ctx` defaulting to 16384, and clamps
`num_predict` to it. The KV-cache memory grows with `num_ctx`: about 0.9 GB extra at 16k for a 7B
model with grouped-query attention. On a low-RAM machine, set `{"max_num_ctx": 8192}`; set `num_ctx` to
pin an exact value.

**Streaming.** Calls stream `/api/chat` and assemble the answer. The HTTP read timeout (provider or model
`config.timeout_s`, default 600 s) therefore applies *between tokens*, so a 10-minute CPU generation that
is still making progress isn't cut off. A truncated answer (`done_reason: length`) fails as
`invalid_output`; it is never parsed as partial JSON.

**One call at a time.** Local providers default to `max_concurrency: 1` per worker process. Ollama queues
the extra requests anyway, and on CPU, parallel long contexts mostly cost memory. Raise it in the
provider's config for batching servers (vLLM) or GPUs with spare memory.

Other useful model config (`ai_models.config`): `{"temperature": 0.4, "keep_alive": "30m", "options": {...}}`.

**Measured on this project's dev machine (no GPU, i7-1355U, 15 GB RAM, Ollama 0.40.19, `qwen2.5:7b`
Q4_K_M):** model load about 30 s, generation 2.4–3.3 tokens/s, about 6 GB resident at a 16k context. A 60-second
video's planning pass takes tens of minutes on this hardware. Use a smaller model, a GPU, or a remote
server for faster turnaround.

**Repairing a broken install.** If every call fails with `llama-server binary not found`, the installation
is incomplete (the runner files in `/usr/local/lib/ollama` are missing). Re-run the official installer:
`curl -fsSL https://ollama.com/install.sh | sh`. Models in `/usr/share/ollama/.ollama/models` are kept.

### OpenAI-compatible servers (vLLM, llama.cpp, LocalAI, LM Studio, TTS and whisper servers)

```
OPENAI_COMPAT_BASE_URL=http://localhost:8000/v1
OPENAI_COMPAT_API_KEY=            # only if the server requires one
```

One adapter covers chat (`/chat/completions`), images (`/images/generations`), speech
(`/audio/speech`), embeddings (`/embeddings`) and transcription (`/audio/transcriptions`). Provider
config `structured_mode` selects `json_schema` (default), `json_object` or `prompt` for servers with
different JSON support. `model_capability_hints` labels discovered models, for example
`{"kokoro": "tts", "sdxl": "image"}`.

### Custom servers

Video: implement the small **Studio Video Protocol v1** (`app/providers/http_video.py`) and set
`VIDEO_SERVER_URL`. Anything else: write an adapter (see [PROVIDERS.md](PROVIDERS.md)).

## Hybrid mode

Hybrid lets each capability choose its location. For example:

| Capability | Location | Model |
|---|---|---|
| LLM (planning) | local | qwen via Ollama |
| Translation | local | (same LLM; the `translate` task ranks balanced) |
| Image | cloud | an OpenAI-compatible image API |
| Video | cloud | a video API behind `http_video` |
| TTS | local | Kokoro via OpenAI-compatible `/audio/speech` |
| Music | cloud | — |

Set this in **Settings → Routing per capability**: choose the *Location* column and optionally pin a
model. The pipeline code is identical in every mode.

## Hardware-aware routing

`app/ai/hardware.py` detects CPU cores, RAM, and NVIDIA GPUs/VRAM (via `nvidia-smi` when present;
nothing is assumed when it is not). A model can declare `requirements`, such as
`{"min_vram_gb": 24, "gpu": true, "min_ram_gb": 32}`. When the provider runs on **this** host
(loopback endpoint, or provider config `same_host: true`) and the requirements aren't met, the model is
marked unavailable with the reason, for example "requires 24 GB VRAM; 0 GB detected", instead of failing
mid-generation. Models on a remote GPU box aren't checked against this machine.
