# PRIVIA 2.0 — Phase 0 audit and implementation plan

Status: approved plan, 3 Dec 2026. Baseline: `main` @ 359d71f (release 1.0.1). Phases 1–3 implemented (see "As built" under 3.1, 3.2 and 3.3).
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

**As built (Phase 2).** Differences from the plan above, and why:

- One conversation per notebook (`notebook_messages`), not a separate conversations table: nothing in the brief needed several chats per notebook.
- Passages are about 1,200 characters (roughly 300 tokens) rather than 800 tokens, and never cross a page boundary, so a citation's page is exact.
- Retrieval fuses BM25 and vector rankings with reciprocal rank fusion. Whether there is enough evidence is decided by how many of the question's content words a passage contains (plus semantic similarity when a real embedding model is installed), not by the fused score, which is not calibrated.
- Without a language model, answers and summaries are quoted passages with citations rather than templated text; comparisons, FAQs, quizzes and flashcards report that they need a model.
- Ollama is now asked for an 8,192-token context on notebook calls (`GenerationOptions.context_tokens`), because its default window silently drops the start of a long prompt.
- `wrap_untrusted` now rewrites an embedded closing tag or END marker, so a source cannot close its own envelope. This protects every caller, not only the Notebook.
- `.docx` is parsed with expat directly, with every DTD and entity hook refusing, because the C ElementTree parser does not expose those hooks.
- Web and file-path sources go through the same permission checks as the tools (`browser:read`, `files:read` with the path); uploads need none because the user picked the file.
- Added beyond the plan: notebooks are included in the data export and in Privacy Center purge, and the release smoke test now reads a PDF into a notebook and checks the cited answer, which proves pypdf and the notebook package are bundled.
- Not built (decided 3 Dec): NotebookLM Enterprise import and YouTube transcript scraping. README "Known limitations" says why.

### 3.3 Voice Agent (Phase 3) — built 6 Dec 2026

As built (differences from the first draft in italics):

- *`apps/api/privia_api/voice_agent.py`*: `VoiceSession` with the state machine (idle, connecting, listening, processing, speaking, interrupted, disconnected, error); `LocalVoiceSession` and `GeminiVoiceSession`. *They live in `apps/api` rather than `services/speech` because both need the container (agent, ToolRuntime, confirmations, audit).* `services/speech` gained the pieces that do not: `streaming.py` (`TurnDetector`, energy-based, with pre-roll) and `live.py` (Gemini Live protocol client, model listing, close-reason mapping).
- **Backend-mediated** Live connection: desktop ↔ `WS /api/v1/voice/live` (Host, Origin and token checked before accept; token as a subprotocol) ↔ Gemini. The key never leaves the backend, so ephemeral tokens are not needed.
- Gemini `toolCall` → `ToolRuntime.execute` directly *(not through the planner: the model already chose the call; ToolRuntime is the gate)*. A call that needs confirmation is stored, shown with the same dialog, and Gemini is told it is waiting; the window's `confirm` goes through the same `resolve_confirmation` as chat. *Tools are off for Gemini by default (their output goes to Google); `system.privacy` is never offered.* On-device mode uses the normal `Agent.run`, so it inherits routing, tools and confirmations unchanged.
- Desktop: AudioWorklet capture to 16 kHz PCM (served from the bundle, CSP unchanged apart from `ws://` loopback), playback queue with barge-in, mic tracks stopped on end, error, navigation away or socket close. *macOS microphone entitlement and usage string added.*
- UI: **Voice** screen with an animated orb, state, live transcript, mute, stop talking, end, typed input, engine switch, Gemini readiness checklist, model and voice pickers, tools toggle, free-tier notice.
- *Desktop installers do not bundle Whisper, so on-device voice there reports itself unavailable and the screen offers Gemini Live.*
- Tests: 53 new Python tests (protocol parsing and client, schema conversion, turn detection, the WebSocket end to end against a fake Gemini and against a real local WebSocket server, confirmations, cloud revocation, quota, one-session rule) and 9 UI tests. CI never contacts Google.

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
- `websockets` (BSD) is now declared directly for the Gemini Live client; it was already installed through `uvicorn[standard]`.
- No new frontend dependencies (AudioWorklet and WebSocket are built in).

## 6. Decisions (owner, 3 Dec 2026)

1. **Accents:** keep the red PRIVIA brand; new screens follow the existing design system.
2. **Pace:** stop after each phase with checks green, screenshots and results, for approval.
3. **Pushing:** each green phase is pushed to `main`; no release until approved.
4. **Scope:** no NotebookLM Enterprise integration and no YouTube transcript scraping; the Notebook accepts pasted or uploaded transcripts. Both are documented as limitations.
