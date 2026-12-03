# PRIVIA 2.0 — Phase 0 audit and implementation plan

Status: approved plan, 3 Dec 2026. Baseline: `main` @ 359d71f (release 1.0.1). Phase 1 implemented (see 3.1, "As built").
Principle kept throughout: **the language model proposes, a deterministic runtime disposes.**

## 1. Audit: what 2.0 can reuse

| Area | What exists today | Reuse for 2.0 | Gap |
|---|---|---|---|
| LLM interface | `LLMProvider` (generate, stream, health_check, structured_output with schema validation), `GenerationResult` already records model, provider, location, tokens, latency | All new providers implement it unchanged | — |
| Cloud providers | `OpenAIProvider` (OpenAI-compatible `/chat/completions`, `base_url` configurable, streaming), `AnthropicProvider` | Gemini, Groq and OpenRouter all expose OpenAI-compatible endpoints, so they become thin subclasses of `OpenAIProvider` instead of three new HTTP clients | No error normalisation for 429/quota; only one cloud provider at a time; 16 % test coverage on `cloud.py` |
| Routing | `LLMRouter`: local (Ollama → heuristic) or one cloud provider, gated by `cloud_processing_enabled` and a per-session permission | Extend into a provider registry + routing policy | Single cloud slot; no fallback chain; keys come from environment, not SecretStore |
| Secrets | `SecretStore` (OS keychain, encrypted-file fallback), `/integrations/secrets` set/delete endpoints, values never returned | Provider keys move here | Providers do not read from it yet |
| Embeddings | `Embedder` interface, offline hashed n-gram embedder, `OllamaEmbedder` | Notebook retrieval uses the same interface | Ollama embedder 25 % covered; no chunk store |
| Retrieval safety | `privia_security.injection` (scan, `wrap_untrusted`), `urls.py` (URL validation), path guard, audit log | Notebook sources are wrapped and scanned exactly like files and web pages today | — |
| Storage | SQLAlchemy engine over SQLite, versioned SQL migrations (0001–0003), FTS for notes, repositories module | New `0004_notebooks.sql`, new repositories | No document/chunk tables |
| Speech | `SttProvider` (faster-whisper), `TtsProvider` (pyttsx3), `/voice/transcribe`, `/voice/synthesize`, `useVoice` push-to-talk, `Waveform` | Stays as the offline voice provider | No session model, no streaming, no WebSocket |
| Agent | Orchestrator with streamed tokens, tool calls through ToolRuntime, confirmation ids bound to the exact action | Voice and Notebook call the same orchestrator/runtime | — |
| API security | Per-launch token, Host/Origin guard, rate limiting, body limits | New routers inherit it; WebSocket routes need the same token and Origin checks | No WebSocket routes yet |
| Tests | 520 Python tests, 31 UI tests, all passing; total coverage 77 % | Same harness (TestClient, mocked HTTP via `httpx.MockTransport`) | — |

Dependencies already present that 2.0 needs: `httpx` (provider HTTP), `websockets` (via `uvicorn[standard]`, for Live API), `sqlalchemy`, `cryptography`.

## 2. Provider facts checked against official docs (3 Dec 2026)

Model IDs and free limits change often, so PRIVIA must discover models at runtime and never hard-code a quota.

- **Gemini**: OpenAI-compatible endpoint `https://generativelanguage.googleapis.com/v1beta/openai/`, streaming and function calling supported. Rate limits are per Google Cloud project (RPM, TPM, RPD; RPD resets at midnight Pacific). **On the free tier Google states prompts and responses are used to improve its products; on the paid tier they are not.** PRIVIA must show this before enabling a free-tier Gemini key.
- **Groq**: OpenAI-compatible at `https://api.groq.com/openai/v1`, free plan limited per model and per organisation; exact numbers live in the user's console and in `x-ratelimit-*` response headers.
- **OpenRouter**: OpenAI-compatible at `https://openrouter.ai/api/v1`. Models ending in `:free` are limited to 20 requests/minute and 50/day (1,000/day after a $10 lifetime credit purchase); failed attempts count. `GET /api/v1/key` reports the remaining daily free requests, which PRIVIA can show.
- **Gemini Live**: WebSocket `BidiGenerateContent`; audio in as raw 16-bit PCM, 16 kHz, little-endian; tool calls arrive as `toolCall` messages that the client must execute and answer. Ephemeral tokens exist (v1alpha, Live API only, default 1 min to connect and 30 min of session).
- **NotebookLM**: the only official API is **NotebookLM Enterprise** (Google Cloud, Gemini Enterprise licence, gcloud auth, alpha). It manages notebooks and sources. There is no chat API.
- **YouTube transcripts**: no official API returns captions for other people's videos (YouTube Data API captions need owner authorisation). Scraping tools use unofficial endpoints.

## 3. Design

### 3.1 AI Model Hub (Phase 1)

- `services/llm/privia_llm/providers/openai_compatible.py`: `GeminiProvider`, `GroqProvider`, `OpenRouterProvider` as subclasses of the existing `OpenAIProvider` (base URL, headers, model discovery via `GET /models`, provider-specific quota reading).
- `services/llm/privia_llm/errors.py` mapping: 401/403 → `ProviderAuthError`, 429 → `RateLimited(retry_after)`, quota exhausted → `QuotaExhausted`, timeouts → `ProviderTimeout`. One retry with backoff for 429; never retry auth errors.
- `services/llm/privia_llm/registry.py`: `ProviderRegistry` (descriptors: id, label, location, capabilities, key name in SecretStore, docs URL); builds providers lazily from SecretStore; health cache per provider.
- Routing policy (stored in settings table): `local_first` (default), `selected` (one provider), `cloud` (explicit), `fallback` (an ordered list **the user ticked**). On quota or outage the router only moves to the next provider in the user's list; otherwise it stops and says so. Every cloud call is recorded in Activity with provider, model, latency, tokens and "left this device".
- Keys: read from SecretStore (`llm.gemini.api_key`, …), environment variables kept as a fallback for development. Never sent to the UI; the UI only sees `configured: true`.
- API: `GET /api/v1/models/providers`, `PUT /api/v1/models/providers/{id}/key`, `DELETE …/key`, `POST …/test`, `GET …/models`, `PUT /api/v1/models/active`, `PUT /api/v1/models/routing`.
- UI: new **AI Model Hub** screen (provider list with status, key panel, test connection, model list with latency, routing policy, free-tier notices) and a compact model switcher in AI Workspace.

**As built (Phase 1).** Differences from the plan above, and why:

- The three adapters live in `providers/cloud.py` next to `OpenAIProvider`, sharing one `OpenAICompatibleProvider` base; a separate module added nothing.
- The new errors are in `privia_shared.errors` as subclasses of `LLMUnavailableError`, so every handler written for 1.0 (the agent degrades to its rules on that error) keeps working. Timeouts stay `LLMUnavailableError` ("did not answer in time") rather than a new class: the chain treats them like an outage.
- `cloud` (explicit) is the existing per-message `prefer: "cloud"`. Backups (`fallback`) are a list that applies in both modes, not a third mode.
- Activity records `cloud.request` (provider, model, reason) and `model.switched` (from, to, reason). Latency and token counts stay on the run record rather than in the audit entry.
- Added beyond the plan: while cloud processing is off, PRIVIA does not contact any provider, not even for a health check; **Test key** is the only call, and only on request. Keys saved through the older Integrations endpoint (`openai_api_key`, `anthropic_api_key`) now land in the same place as AI Model Hub keys, so the router finally uses them.

### 3.2 Notebook (Phase 2)

- Migration `0004_notebooks.sql`: `notebooks`, `notebook_sources`, `notebook_chunks` (+ FTS5 table for lexical search), `notebook_chunk_vectors`, `notebook_conversations`, `notebook_messages`, `notebook_artifacts`. Every query is scoped by `notebook_id`.
- `packages/notebook/privia_notebook/`: `extract/` (txt, md, pdf, docx, html), `chunker.py` (heading/paragraph aware, ~800 tokens, overlap, page and offset kept), `index.py` (embeddings via existing `Embedder`; hybrid score = vector + BM25 from FTS5), `answer.py` (grounded generation).
- Grounding: retrieved chunks are wrapped with `wrap_untrusted` and numbered `[S1]…`; the model must answer only from them and cite ids; PRIVIA then **verifies every citation id exists in what was retrieved** and drops anything else; if retrieval confidence is below a threshold it answers "not enough evidence in this notebook's sources" without calling the model. Notebook chat has no tool access at all.
- Sources: file sources go through the existing path guard (allowed folders only); URLs through `urls.py` (no private/loopback addresses, size and type limits). Injection scan results are shown on the source card.
- Generators (summary, compare, study guide, FAQ, quiz, flashcards, research brief) are prompt templates over the same grounded pipeline, saved as `notebook_artifacts`, exportable as Markdown.
- UI: **Notebook** screen with notebooks list, chat with streamed answers and clickable citations, source library with status and excerpt viewer.

### 3.3 Voice Agent (Phase 3)

- `services/speech/privia_speech/session.py`: `VoiceSession` state machine (idle, connecting, listening, processing, speaking, interrupted, disconnected, error) with expiry and cleanup.
- Providers: `LocalVoiceProvider` (faster-whisper + pyttsx3, energy-based voice activity detection, turn-based) and `GeminiLiveProvider`.
- **Backend-mediated** Live connection: desktop ↔ PRIVIA backend WebSocket (`/api/v1/voice/live`, same token and Origin checks) ↔ Gemini. The key never leaves the backend, so ephemeral tokens are not needed. Gemini `toolCall` messages are turned into the normal agent → ToolRuntime path; anything that needs confirmation pauses the voice turn and shows the same confirmation dialog.
- Desktop: AudioWorklet capture to 16 kHz PCM, playback queue with barge-in (stop playback when the user speaks), mic tracks stopped on end, error, navigation away or socket close.
- UI: **Voice Agent** screen with waveform, state, live transcript, mute, end, provider/voice/language pickers and a local/cloud badge.

## 4. Milestones

| Phase | Deliverable | Rough size |
|---|---|---|
| 1 | Model Hub: 3 providers, registry, routing policy, SecretStore keys, UI, ~40 tests | 1 working session |
| 2 | Notebook: migration, ingestion (txt/md/pdf/docx/url), hybrid retrieval, grounded chat with verified citations, generators, UI, ~45 tests | 1–2 sessions |
| 3 | Voice Agent: session model, local + Gemini Live providers, WebSocket, tool path, UI, ~30 tests | 1–2 sessions |
| 4 | Integration: navigation, onboarding, Privacy Center and Activity updates, docs, packaging check, release 2.0 | 1 session |

Each phase ends green (ruff, black, mypy, pytest, eslint, tsc, vitest, cargo clippy, and a release dry run when packaging is touched) before the next starts.

## 5. New dependencies (proposed)

- `pypdf` (BSD, pure Python) for PDF text with page numbers. DOCX is read with the standard library (`zipfile` + XML), no dependency.
- No new frontend dependencies planned (AudioWorklet and WebSocket are built in).

## 6. Decisions (owner, 3 Dec 2026)

1. **Accents:** keep the red PRIVIA brand; new screens follow the existing design system.
2. **Pace:** stop after each phase with checks green, screenshots and results, for approval.
3. **Pushing:** each green phase is pushed to `main`; no release until approved.
4. **Scope:** no NotebookLM Enterprise integration and no YouTube transcript scraping; the Notebook accepts pasted or uploaded transcripts. Both are documented as limitations.
