# API

FastAPI publishes the full schema at **`/api/docs`** (Swagger UI) and `/api/openapi.json`.
Every endpoint except register, login, health and signed media requires `Authorization: Bearer <token>`.
Projects are owner-scoped: another user's project returns **404**, not 403, so existence is not leaked.

## Auth
| Method | Path | |
|---|---|---|
| POST | `/api/auth/register` | `{email, password(≥10), display_name}` → token. The first user is admin. |
| POST | `/api/auth/login` | → `{access_token, user}` |
| GET | `/api/auth/me` | |

## Catalog
`GET /api/meta/catalog` returns languages, visual styles, aspect ratios, render profiles and duration presets.
`GET /api/meta/providers` returns active adapters, models and capabilities (never credentials).

## Projects
| Method | Path | |
|---|---|---|
| GET/POST | `/api/projects` | list (with progress summary and thumbnail) / create (`title, prompt, target_duration_s, primary_language, visual_style, master_aspect, settings`) |
| GET/PATCH/DELETE | `/api/projects/{id}` | |
| GET | `/{id}/estimate` | shots, scenes, words, provider cost (`null` when unknown) |
| POST | `/{id}/generate` | plan and generate; `{renders?: [{profile, language?, subtitle_mode}]}` → 202 |
| POST | `/{id}/extend` | `{prompt, duration_s}` adds a continuation |
| POST | `/{id}/localize` | `{language, renders?}` translate and voice; visuals reused |
| POST | `/{id}/cancel` | cancels queued jobs and asks running jobs to stop |
| GET/POST | `/{id}/renders` | list / create a render for a (profile, language, subtitle_mode) |

## Prompts
`GET/POST /{id}/prompts`, `PATCH/DELETE /{id}/prompts/{pid}`, `POST /{id}/prompts/reorder {ids}`.

## Timeline
| Method | Path | |
|---|---|---|
| GET | `/{id}/structure?language=` | chapters → scenes → shots (current take, lines, signed media URLs), characters, environments, languages |
| GET/PATCH/DELETE | `/{id}/shots/{shotId}` | edit `action, camera, target_duration_s, transition_in, character_ids` |
| POST | `/{id}/shots/{shotId}/regenerate` | `{visual, voice}` |
| GET | `/{id}/shots/{shotId}/takes` | all takes |
| POST | `/{id}/shots/{shotId}/select-take` | `{take_id}` |
| POST | `/{id}/scenes/{sceneId}/regenerate` | |
| POST | `/{id}/scenes/{sceneId}/reorder` | `{ids}` |
| PATCH | `/{id}/lines/{lineId}` | `{text?, delivery?}` |
| DELETE | `/{id}/chapters/{chapterId}` | |

## Characters and assets
`GET/POST /{id}/characters`, `PATCH/DELETE /{id}/characters/{cid}`,
`POST /{id}/characters/{cid}/references` (multipart: `file`, `notes`, `rights_confirmed=true`; PNG, JPEG or WebP, ≤ 25 MB),
`GET /{id}/environments`, `GET /{id}/assets?kind=`.

Media is served at `GET /api/assets/{assetId}/content?sig=…` with a signed, expiring URL bound to one asset.
It supports HTTP Range requests for video seeking; add `&download=true` for an attachment.

## Jobs and progress
| Method | Path | |
|---|---|---|
| GET | `/{id}/progress` | per-stage totals, overall %, `active` |
| GET | `/{id}/jobs?scope=current\|all` | |
| POST | `/{id}/jobs/{jobId}/retry` | re-queue and un-block downstream |
| POST | `/{id}/jobs/retry-failed` | |
| GET | `/{id}/events?token=` | **Server-Sent Events**: `job` events `{job_id, event, status, progress, message, kind, label, stage, target_type, target_id, at}` and `ping` |

## Plan documents and versions
`GET /{id}/documents`, `PATCH /{id}/documents/{brief|outline|metadata}` (marks the document user-edited),
`GET/POST /{id}/versions`, `POST /{id}/versions/{n}/revert`.

## Errors
`401` unauthenticated · `404` not found or not yours · `409` conflicting state (generation running,
already planned) · `413` upload too large · `415` wrong file type · `422` validation · `429` rate limit (`Retry-After`).

## AI providers, models and routing
Admin-only unless noted. Secrets never appear in responses; providers expose `secret_ref` (a variable name) and `secret_configured`.

| Method | Path | |
|---|---|---|
| GET | `/api/ai/overview` | (any user) system policy, env locks, routing preview per capability with eligibility reasons, providers + models + health, adapter catalog, hardware |
| PUT | `/api/ai/policy` | `{mode?, profile?, fallback?, allow_dev?, capabilities?: {cap: {models: [id…], location, fallback}}}`; `409` for fields locked by env |
| GET | `/api/ai/hardware` | CPU / RAM / GPU / VRAM detection |
| POST | `/api/ai/providers` | `{slug, display_name, adapter, base_url?, secret_ref?, location: auto\|local\|cloud, config?}` |
| PATCH/DELETE | `/api/ai/providers/{id}` | dev provider: enable/disable only |
| POST | `/api/ai/providers/{id}/test` | health check → `{status: online\|offline\|configuration_error\|auth_error\|rate_limited\|unknown, detail, latency_ms}` |
| POST | `/api/ai/providers/{id}/discover` | register models the provider reports |
| POST | `/api/ai/providers/{id}/models` | manual model registration (capability, model_name, tiers, limits, languages, cost, requirements, config) |
| PATCH/DELETE | `/api/ai/models/{id}` | |
| POST | `/api/ai/models/{id}/test` | tiny real request (LLM one-word reply, embedding vector); media models → health |
| GET/PUT | `/api/projects/{id}/ai` | (owner) project policy override + routing preview |
| GET | `/api/projects/{id}/ai/route?capability=&task=` | (owner) the exact chain for one task |
| GET | `/api/projects/{id}/generations?capability=` | (owner) generation records |
| GET | `/api/projects/{id}/shots/{shotId}/generations` | (owner) records for a shot's takes and lines (audit) |
