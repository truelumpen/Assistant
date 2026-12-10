// What the page does when the server says no, or doesn't answer at all.
// Run with: node --test tests/frontend/

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

import { dom, ok, refused, settle } from "./dom.mjs";

const { api, ApiError, problem } = await import("../../static/js/api.js");
const { els, state } = await import("../../static/js/state.js");
const { saveSettings } = await import("../../static/js/settings.js");
const { showReasoning } = await import("../../static/js/composer.js");
await import("../../static/js/plugins.js");

const lost = () => new TypeError("Failed to fetch"); // what fetch throws when the connection is gone
const [askRadio, fullRadio] = dom.radios.access;

beforeEach(() => {
  dom.answers.length = dom.requests.length = dom.alerts.length = 0;
  state.me = { full_access: 1, reasoning: 0, default_prompt: "" };
  state.currentId = null;
  state.chats = [];
  state.pending = [];
  els.toast.textContent = "";
  els.input.value = "";
});

test("api: an error answer throws with the server's words; a good one is returned", async () => {
  dom.answers.push(refused(422, "Unknown timezone"), refused(503), ok({ fine: true }));
  await assert.rejects(api("/x"), (err) => err instanceof ApiError && err.status === 422 && err.message === "Unknown timezone");
  const err = await api("/x").catch((e) => e);
  assert.equal(problem(err, "Try again."), "Try again."); // no explanation sent: the caller's own words
  assert.deepEqual(await (await api("/x")).json(), { fine: true });
  assert.equal(problem(lost(), "Connection lost."), "Connection lost.");
});

test("api: logged out sends the user to the login page", async () => {
  dom.answers.push(refused(401, "Not logged in"));
  await assert.rejects(api("/x"));
  assert.equal(location.href, "/login");
});

test("a failed permission save is not shown as saved", async () => {
  // The user has full permission and picks "Ask me first"; the server is down.
  dom.answers.push(refused(503, "High usage right now."));
  askRadio.checked = true;
  fullRadio.checked = false;
  await askRadio.onchange();
  assert.equal(state.me.full_access, 1);             // the page still knows the truth
  assert.equal(fullRadio.checked, true);             // and shows it: no false "Ask me first"
  assert.match(els.toast.textContent, /High usage/);

  dom.answers.push(ok({ full_access: false }));     // and when it does save, it shows
  await askRadio.onchange();
  assert.equal(state.me.full_access, false);
});

test("saveSettings changes the page's copy only after the server saved", async () => {
  dom.answers.push(lost());
  await assert.rejects(saveSettings({ reasoning: true }));
  assert.equal(state.me.reasoning, 0);
});

test("the reasoning switch stays where it was when saving fails", async () => {
  showReasoning();
  assert.equal(els.reasoningLabel.textContent, "Fast");
  dom.answers.push(refused(503));
  await els.reasoning.onclick();
  assert.equal(els.reasoningLabel.textContent, "Fast");
  assert.equal(els.reasoning.attributes["aria-pressed"], "false");
  dom.answers.push(ok({ reasoning: true }));
  await els.reasoning.onclick();
  assert.equal(els.reasoningLabel.textContent, "Reasoning");
  assert.equal(els.reasoning.attributes["aria-pressed"], "true");
});

test("a chat that can't be created gives the message back and frees the box", async () => {
  els.input.value = "Remind me to call mom";
  dom.answers.push(refused(503, "The server is busy."));   // POST /api/chats
  await els.composer.fire("submit");
  await settle();
  assert.equal(state.replying, false);                      // not stuck on the stop button
  assert.equal(els.send.textContent, "↑");
  assert.equal(els.send.disabled, false);
  assert.equal(els.input.value, "Remind me to call mom");   // nothing was lost
  assert.match(els.toast.textContent, /busy/);
  assert.deepEqual(dom.requests.map((r) => r.path), ["/api/chats"]);  // and no message was sent anywhere
});

test("a refused message shows the server's reason and frees the box", async () => {
  els.input.value = "Hi";
  dom.answers.push(ok({ id: 5, title: null }), refused(429, "Wait for your other replies to finish."));
  await els.composer.fire("submit");
  await settle();
  assert.equal(state.replying, false);
  assert.equal(els.send.disabled, true);  // empty box again: nothing to send, as before typing
});

test("an upload that fails, or loses the connection, leaves no chip and no dead Send button", async () => {
  for (const answer of [refused(413, "Files can be at most 10 MB."), lost()]) {
    dom.alerts.length = 0;
    dom.answers.push(answer);
    els.fileInput.files = [new File(["x"], "big.pdf")];
    els.fileInput.onchange();
    await settle();
    assert.deepEqual(state.pending, []);
    assert.equal(dom.alerts.length, 1);
    els.input.value = "text";
    els.input.fire("input");
    assert.equal(els.send.disabled, false);  // not waiting forever on an "uploading" file
    assert.match(dom.alerts[0], /upload big.pdf|10 MB/);
  }
});

test("adding a connector: the form comes back after a refusal and after a lost connection", async () => {
  dom.answers.push(refused(400, "Couldn't reach an MCP server at that URL."));
  await els.connectorForm.onsubmit({ preventDefault() {} });
  assert.equal(els.connectorError.textContent, "Couldn't reach an MCP server at that URL.");
  assert.equal(els.connectorError.hidden, false);
  assert.equal(dom.connectorButton.disabled, false);
  assert.equal(dom.connectorButton.textContent, "Add");

  dom.answers.push(lost());
  await els.connectorForm.onsubmit({ preventDefault() {} });
  assert.equal(dom.connectorButton.disabled, false);  // was left on "Connecting…" for good
  assert.equal(els.connectorError.textContent, "Couldn't add that connector.");
});

test("a plugin switch that didn't save is redrawn from the server, with a note", async () => {
  const plugin = { id: "memory", name: "Memory", description: "", status: "ready", enabled: true, needs_account: false };
  dom.answers.push(ok({ plugins: [plugin], connectors: [] }));
  await dom.byId('selector:[data-tab="plugins"]').fire("click");
  const input = els.pluginGrid.children[0].children[2].children[0];
  dom.requests.length = 0;

  input.checked = false;  // the user switches Memory off; the server refuses
  dom.answers.push(refused(503), ok({ plugins: [plugin], connectors: [] }));
  await input.onchange();
  assert.match(els.toast.textContent, /Memory wasn't switched off/);
  assert.deepEqual(dom.requests.map((r) => r.method), ["PUT", "GET"]);
  assert.equal(els.pluginGrid.children[0].children[2].children[0].checked, true);  // still on, as on the server
});
