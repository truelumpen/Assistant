# Assistant

A self-hosted personal AI assistant that runs on a single home GPU.
Sign in with Google and chat. It searches the web, reads pages, remembers what
you tell it, and asks before doing anything on your behalf. Everything is served
from an RTX 3060 (12 GB) running [Ollama](https://ollama.com) with `qwen3.5:9b`.

Live at **assistant.truelumpen.dev** (online 09:00–21:00, when the server is on).

## How it works

```
Browser ── HTTPS ── Cloudflare Tunnel ── FastAPI app ── Ollama (GPU)
                                          │      │
                                       SQLite  SearXNG
```

- **Agent loop.** The model can call tools. Their results go back to the model,
  and it keeps going until it can answer, up to 30 rounds, then one
  last round without tools to say what's done and what's left (`app/agent.py`).
  Each tool is a small async function with a description (`app/tools/`).
- **Approval gate.** Tools that act on the world are marked `risky`. In
  "Ask me first" mode the reply pauses on an Allow/Deny card until the user
  decides (`app/approvals.py`); that covers clicks, keys and typing in the cloud
  browser too. New accounts start with full permission (no cards while you chat)
  and can switch in Settings. The decision is made on the server when the tool
  runs, from the settings as they are at that moment, not from what the page shows.
- **Memory.** The model saves short facts with `remember`. They go into
  every new conversation and can be reviewed and deleted in Settings.
- **Files, images and voice.** Uploaded documents (PDF, Word, text, code)
  are turned into text once, at upload time. Images go to the model as they are
  when it supports vision. Voice clips are transcribed by Whisper on the CPU,
  which leaves all the VRAM for the chat model. The text lands in the message
  box so you can check it before sending (`app/uploads.py`, `app/voice.py`).
- **Scheduled tasks.** "Remind me tomorrow at 5 pm" saves a task; a loop in the
  app runs it at that time and answers in the chat it was asked in. With full
  permission a scheduled run can do what a chat can. Whatever a chat would ask
  about (everything risky in "Ask me first" mode, and connector tools always) is
  declined and explained, since nobody is there to answer; and a task can't
  schedule another. The reply also goes to
  Telegram if connected. A run cut short by a restart is reported, not run
  again: it may already have done something. The
  model names the day ("tomorrow", "friday") and time, and the code does the
  date arithmetic: the 9B model got "tomorrow" wrong. Times follow the user's
  timezone (from the browser); tasks due while the server sleeps run when it
  wakes, marked late (`app/tools/tasks.py`, `app/scheduler.py`).
- **Settings.** A default prompt added to every chat, the scheduled tasks, and a
  System/Light/Dark theme built on CSS `light-dark()` colours.
- **Plugins.** Web search and the cloud computer are built in and always on.
  Users switch the rest on or off. Everything that needs no account is on by
  default: memory, scheduled tasks and Maps (a Google Maps Embed of a place or
  route, kept with the message). A switched-off
  plugin's tools stay visible to the model but only answer "this is off", so the
  assistant replies with one line saying what to switch on instead of improvising
  with other tools. GitHub, Notion and Telegram are connected per user with
  OAuth (or a bot link) and start off. Tokens are
  encrypted at rest with Fernet and never reach the model. Any MCP server can be
  added by URL as a **custom connector**; its tools always need approval
  (`app/plugins/`).
- **Cloud computer.** Each user can switch on a private Chromium and shell in
  its own container, and watch it work live beside the chat, or take over with
  their own mouse and keyboard. The model browses by structure: every button,
  link and field on the page gets a number, and it clicks `[12]` rather than
  guessing pixels, which a 9B model does far more reliably. Isolation, in layers:
  - only the **computer manager** (`sandbox/manager/`) can touch Docker, and it
    only ever starts one fixed image, for "user N", with fixed limits
    (1 CPU, 3 GB, no capabilities, read-only system, no privilege escalation);
  - computers sit on an **internal network**; their only way out is a **proxy**
    that refuses private and local addresses (`sandbox/proxy/squid.conf`);
  - each computer obeys only **its own token**, so computers can't command each other;
  - idle computers stop after 15 minutes; logins persist in a per-user volume
    until the user presses Reset. A volume past `COMPUTER_DISK_MB` (2 GB) stops
    its computer until Reset. This is checked every 30 seconds, not a hard quota.
- **My computer.** A one-file bridge (`bridge/assistant-bridge.py`, standard
  library only) lets the assistant list, read and write files and run commands
  on the user's own Linux or Mac. It pairs with a one-time code and then only
  connects *out*, long-polling the server over HTTPS, so nothing on the user's
  machine is exposed. Only a hash of its token is stored, Disconnect revokes it
  at once, writes and commands need approval, and `--ask` adds a second,
  local yes/no in the terminal.
- **Screen control** (sway and macOS) through the same bridge: screenshots,
  clicks, typing, keys and scrolling. Positions are 0-1000 across and down the
  screenshot, which is how the vision model answers by itself (measured: within
  about 1% of the true centre), so screen size and Retina scaling never matter.
  Every action replies with a fresh screenshot, and only the newest stays in the
  model's context. If the model tries to act without having looked, it's shown
  the screen instead, *before* anyone is asked to approve a blind click.
  `--no-screen` keeps the screen off limits. A **mini window** (`/?mini`) keeps the chat
  beside your apps; in sway, float it with
  `for_window [title="^Assistant mini$"] floating enable, sticky enable`.
- **Safe web reading.** `open_page` refuses localhost and private-network
  addresses, including through redirects, and connects to the very address it
  checked, so a name can't pass the check and then lead into the server's own
  network. Custom connectors go through the same kind of check on every request.
- **Prompt injection.** Once text from outside (a page, an email, a file) is in
  a chat, the ways to send data out need approval: a link that didn't appear in
  the chat or a tool's result, typing text the user didn't write, commands, and
  saving to memory or the schedule (`app/agent.py`). Replies can't load images
  from other sites (a CSP, and such images become links).
- **Facts.** Questions like "how many…", "when…", "who…" get a note, for the
  model only, to search before answering: from memory, the 9B model invents
  counts and dates.
- **One GPU, many users.** A small gate lets two replies generate at once and
  queues eight more. Anyone past that is told it's busy instead of the server
  falling over (`app/llm.py`).
- **Streaming.** Ollama's token stream is passed straight to the browser as
  Server-Sent Events, so words appear as they are generated (`app/chat.py`).
- **Google sign-in** with a signed, 30-day session cookie (`app/auth.py`).
- **No frontend build step.** Plain HTML, CSS and JavaScript (`static/`). Markdown is
  rendered with `marked` and sanitised with `DOMPurify`.

## Evals

Unit tests (`tests/`) check the code with a fake model. The evals (`evals/`)
check the assistant as a whole: the real model, prompt and tools, scored
automatically, each case run several times because the model samples. They
cover answer length, looking facts up, tool choice, switched-off plugins, the default prompt, scheduled tasks and a full purchase on
[Buysen](https://buysen.truelumpen.dev) with the cloud computer, which only
passes if the purchase really shows on Buysen's own purchases page.

Each run has its own throwaway database folder and a test user whose id no
account can have, and removes only the Buysen accounts it created itself.

```bash
./evals/run.sh            # on the server; writes evals/results.md
./evals/run.sh length     # one group: length, facts, tools, plugins, prompt, tasks, computer
```

Latest: [`evals/results.md`](evals/results.md). The evals already earned their
keep: they caught the model listing its own cloud computer's files when asked
about the user's computer, which led to the "this is off" stand-in tools.

## Roadmap

- [x] Phase 1: Google login, streaming chat, chat history, load limits, mobile layout
- [x] Phase 2: tool use with an approval toggle, web search, long-term memory
- [x] Phase 3: file and image uploads, voice input
- [x] Phase 4: a sandboxed terminal and browser for each user, with a live view
- [x] Plugins: GitHub, Notion, Telegram, custom MCP connectors
- [x] Night page: a Cloudflare Worker game while the server sleeps (`night/`)
- [x] Phase 5: reminders and scheduled tasks
- [x] Bridge to your own computer: files and commands (Linux, macOS)
- [x] Bridge: screen control (sway, macOS), with a mini chat window beside it

## Run it locally

Needs [uv](https://docs.astral.sh/uv/), Docker and a running Ollama.

```bash
cp .env.example .env        # then fill in the secrets and the Google keys
ollama pull qwen3.5:9b
docker compose up -d searxng
docker compose --profile build build computer-image   # only for the cloud computer
docker compose up -d computer-manager egress-proxy
uv run uvicorn app.main:app --reload
```

Open http://localhost:8000. In the Google OAuth client, add
`http://localhost:8000/auth/callback` as an authorised redirect URI.

Tests use a fake model, so they need no GPU:

```bash
uv run pytest
node --test tests/frontend/    # what the page does when the server says no
```

## Deploy

On the server (Docker, Ollama on the host, Cloudflare Tunnel):

```bash
./deploy.sh
```

The app listens on `localhost:8100`. Point the tunnel at it:
`assistant.truelumpen.dev → http://localhost:8100`.
