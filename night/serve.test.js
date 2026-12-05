// Run with: node --test night/
import assert from "node:assert/strict";
import { test } from "node:test";
import { serve } from "./serve.js";

const GAME = "<title>{{SITE}} is asleep</title>";
const page = (url) => new Request(url, { headers: { accept: "text/html,application/xhtml+xml" } });
const origin = (status) => async () => new Response("from origin", { status });

test("passes the real site through when it's up", async () => {
  const resp = await serve(page("https://assistant.truelumpen.dev/"), origin(200), GAME);
  assert.equal(await resp.text(), "from origin");
});

test("keeps the app's own errors, including 'too busy'", async () => {
  for (const status of [404, 500, 503]) {
    const resp = await serve(page("https://assistant.truelumpen.dev/"), origin(status), GAME);
    assert.equal(await resp.text(), "from origin");
  }
});

test("shows the game with the site's name when the tunnel is down", async () => {
  const resp = await serve(page("https://buysen.truelumpen.dev/projects"), origin(530), GAME);
  assert.equal(resp.status, 503);
  assert.equal(await resp.text(), "<title>Buysen is asleep</title>");
});

test("shows the game when the origin can't be reached at all", async () => {
  const fail = async () => { throw new Error("connection refused"); };
  const resp = await serve(page("https://assistant.truelumpen.dev/"), fail, GAME);
  assert.equal(await resp.text(), "<title>Assistant is asleep</title>");
});

test("API calls get a plain 503, not the game", async () => {
  const api = new Request("https://assistant.truelumpen.dev/api/chats", { headers: { accept: "application/json" } });
  const resp = await serve(api, origin(502), GAME);
  assert.equal(resp.status, 503);
  assert.match(await resp.text(), /asleep/);
  assert.equal(resp.headers.get("content-type"), "text/plain;charset=UTF-8");
});
