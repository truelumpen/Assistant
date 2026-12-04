# Assistant

A self-hosted personal AI assistant that runs on a single home GPU.
Sign in with Google, chat, and watch replies stream in, all served from an
RTX 3060 (12 GB) running [Ollama](https://ollama.com) with `qwen3.5:9b`.

Live at **assistant.truelumpen.dev** (online 09:00–21:00, when the server is on).

## How it works

```
Browser ── HTTPS ── Cloudflare Tunnel ── FastAPI app ── Ollama (GPU)
                                             │
                                          SQLite
```

- **One GPU, many users.** A small gate lets two replies generate at once and
  queues eight more. Anyone past that is told it's busy instead of the server
  falling over (`app/llm.py`).
- **Streaming.** Ollama's token stream is passed straight to the browser as
  Server-Sent Events, so words appear as they are generated (`app/chat.py`).
- **Google sign-in** with a signed, 30-day session cookie (`app/auth.py`).
- **No frontend build step.** Plain HTML, CSS and JavaScript (`static/`). Markdown is
  rendered with `marked` and sanitised with `DOMPurify`.

## Roadmap

- [x] Phase 1: Google login, streaming chat, chat history, load limits, mobile layout
- [ ] Phase 2: tool use with an approval toggle, web search, long-term memory
- [ ] Phase 3: file and image uploads, voice input
- [ ] Phase 4: a sandboxed terminal and browser for each user, with a live view
- [ ] Phase 5: plugins page (Gmail, Google Calendar), reminders
- [ ] Phase 6: desktop bridge to your own computer, Telegram / Slack / Discord

## Run it locally

Needs [uv](https://docs.astral.sh/uv/) and a running Ollama.

```bash
cp .env.example .env        # then fill in SESSION_SECRET and the Google keys
ollama pull qwen3.5:9b
uv run uvicorn app.main:app --reload
```

Open http://localhost:8000. In the Google OAuth client, add
`http://localhost:8000/auth/callback` as an authorised redirect URI.

Tests use a fake model, so they need no GPU:

```bash
uv run pytest
```

## Deploy

On the server (Docker, Ollama on the host, Cloudflare Tunnel):

```bash
git pull
docker compose up -d --build
```

The app listens on `localhost:8100`. Point the tunnel at it:
`assistant.truelumpen.dev → http://localhost:8100`.
