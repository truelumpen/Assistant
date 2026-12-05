# Night page

The home server is off from 21:00 to 09:00 (Chicago). This Cloudflare Worker
sits in front of `assistant.truelumpen.dev` and `buysen.truelumpen.dev`, passes
every request through, and only when the origin doesn't answer serves a small
original game, **Let it sleep**, with a countdown to 09:00.

- `game.html`: the game, one self-contained file (canvas, no libraries).
- `serve.js`: when to show it (origin down, a page load) and when not (the
  app's own errors, API calls).
- `worker.js`: the two-line Worker entry point.

```bash
node --test               # tests for serve.js
npx wrangler deploy       # needs CLOUDFLARE_API_TOKEN (Workers Scripts + Routes: Edit)
```

To preview the game, open `game.html` in a browser.
