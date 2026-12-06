# Privacy

The short version: PRIVIA runs on your machine, stores everything in one SQLite
file you own, sends nothing anywhere by default, and can show you and delete
every byte it keeps.

---

## What runs where

| Component | Default | Leaves your machine? |
|---|---|---|
| Language model | Ollama, locally | No |
| Speech to text | Whisper, locally | No |
| Text to speech | OS voices | No |
| Embeddings | Local, in-process | No |
| Database | SQLite at `~/.privia/privia.db` | No |
| Notes, memories, drafts | Local | No |
| Calendar | iCalendar files at `~/.privia/calendar` | No |
| Email | Local mailbox at `~/.privia/mail` | No, until you configure SMTP |
| Web pages | Fetched only when you ask | The request itself |
| Cloud model | Disabled | Only when you enable it |
| Voice, on this device | Whisper and OS voices, locally | No |
| Voice, Gemini Live | Off; you start each session | Your voice, for the length of the session, once cloud processing and `cloud:inference` are allowed |
| AI Model Hub "Test key" | Only when you press it | Your API key, to list the provider's models. No conversation |

The only outbound connection PRIVIA makes on its own initiative is fetching a
web page you asked it to read.

---

## What is stored

Everything lives in one SQLite file:

| Table | Contents | Cleared by |
|---|---|---|
| `sessions`, `messages` | Your conversations | Delete conversations |
| `runs`, `tool_calls`, `tool_results` | What the agent did | Delete conversations |
| `memories`, `memory_vectors` | Facts you asked it to remember | Delete memories |
| `notes` | Your notes | Per note |
| `email_drafts` | Drafts, and sent metadata | Per draft |
| `permissions` | What you granted | Revoke everything |
| `audit_events` | The activity log | Delete audit log |
| `settings` | Your preferences | — |
| `notebooks`, `notebook_sources`, `notebook_chunks`, `notebook_messages`, `notebook_artifacts` | Notebook sources (their extracted text, never the original file), questions, answers and generated documents | Delete the notebook, or Delete notebooks in the Privacy Center |

**Not stored:** passwords, API keys, or tokens. Those live in the OS keychain or
an encrypted file, and are excluded from exports by design.

---

### Notebook sources

When you add a file, PRIVIA extracts its text and keeps only that text, split
into passages, in the database. The file itself is not copied. A web page is
fetched once, when you add it, through the same address guard as the web reader
(no private or local network addresses), and only after you allow
`browser:read`. Notebook questions are answered by your local model unless you
have allowed a cloud model, in which case the question and the matching
passages go to that provider. Exports include notebooks.

## Cloud processing

Off by default. Turning it on requires three separate things:

1. A provider with an API key, added in **AI Model Hub** (or, for headless
   setups, in your configuration). Saving a key sends nothing.
2. `CLOUD_PROCESSING_ENABLED=true`, or the toggle in the Privacy Center, which
   shows exactly what would be sent before you confirm.
3. The `cloud:inference` capability.

While cloud processing is off, PRIVIA does not contact any cloud provider at
all, not even to check a key. The **Test key** button in AI Model Hub is the one
exception, and only when you press it: it lists the provider's models with your
key and sends no conversation.

When it is on:

- **Sent:** your message, recent conversation context, and the text of content
  you asked about.
- **Not sent:** your files themselves, your credentials, your audit log, your
  memories unless relevant to the message.
- **Where it goes:** only to the cloud model you chose. If you ticked backups in
  AI Model Hub, the same request may go to them, in your order, when the chosen
  model runs out of quota, is rate limited, rejects its key or fails. With no
  backups ticked (the default), a failing cloud model falls back to your local
  model. PRIVIA never picks a cloud provider for you.
- The status bar reads "Cloud enabled", every reply is labelled with where it
  was processed, and Activity records each cloud request and each model switch
  (provider, model and reason; never the content).

Turning it off takes one click and takes effect immediately.

### What each provider does with your data

PRIVIA shows this on each provider's card before you save a key. In short:

| Provider | Notes |
|---|---|
| Google Gemini | On the free tier Google uses prompts and responses to improve its products, and human reviewers may read them. Google asks people not to send sensitive, confidential or personal information on the free tier. |
| Groq | Handled under Groq's data policy. Free tier with per-minute and per-day limits. |
| OpenRouter | Forwards to the company that runs the model you pick; both policies apply, and some free models log prompts. |
| OpenAI, Anthropic | Handled under each company's API data policy. Paid. |

Provider policies change. Read the provider's own terms before sending anything
private.

### Gemini Live (voice)

Gemini Live is a cloud voice session. It needs the same three things as cloud
processing, and you start every session yourself; PRIVIA never switches a voice
conversation to the cloud on its own. While it runs:

- **Sent to Google:** your microphone audio, anything you type into the
  session, and a short instruction from PRIVIA (its name, the date, the rules
  below). Not your memories, files, calendar or conversation history.
- **Tools are off by default.** If you switch on "Let Gemini use PRIVIA's
  tools", what a tool returns (a file's text, an email, a note) is sent to
  Google so the model can talk about it. The permissions you granted still
  decide what a tool can reach, and changes still wait for your approval.
  Gemini is never offered the privacy switch itself.
- **Kept on your computer:** the transcript of what was said, saved with your
  other conversations, and an Activity record of when each session started and
  ended. PRIVIA's backend holds the connection to Google, so the key never
  reaches the app window, and no audio is written to disk.
- **Free tier:** Google may use what you send to improve its products and
  limits daily use. PRIVIA says so each time a session starts.
- Turning cloud processing off, or revoking `cloud:inference`, ends a running
  Gemini Live session within seconds.

---

## Memory

Memory stores only what you explicitly ask it to. It:

- refuses anything containing credentials or financial identifiers, and anything
  that matches a live-credential pattern,
- records provenance on every entry, so "why do you know that?" is answerable,
- is fully inspectable and deletable, entry by entry,
- can be switched off entirely.

---

## Telemetry

There is none. No analytics, no crash reporting, no usage statistics, no update
pings. There is no telemetry sink anywhere in the codebase; the
`TELEMETRY_ENABLED` flag only affects how long local metrics are retained in
memory.

Your data is never used to train anything.

---

## Logs

Structured logs go to stderr and a rotating file in `~/.privia/logs`. Every field
passes through a redactor first. The logger explicitly refuses to record file
contents, email bodies, page text or full command output.

---

## Your rights, as buttons

| You want to | Do this |
|---|---|
| See everything stored about you | Privacy Center → Export everything |
| See what it did | Activity, or `GET /api/v1/audit` |
| Delete conversations | Privacy Center → Delete conversations |
| Delete memories | Privacy Center → Delete memories |
| Delete the audit log | Privacy Center → Delete audit log |
| Revoke all access | Privacy Center → Revoke everything |
| Delete absolutely everything | `rm -rf ~/.privia` |

The export is complete, portable JSON. There is no server-side copy, because
there is no server.

---

## Data retention

Nothing expires on its own. PRIVIA keeps what you keep and deletes what you
delete. If you set a retention period for cloud requests, it is recorded and
surfaced in the Privacy Center, but the enforcement of retention on the
provider's side is the provider's, not ours, and we say so rather than implying
otherwise.
