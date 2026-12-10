// Drawing messages: text, attachments, tool steps, approval cards, and the
// "Thinking…" placeholder. Also reads the streamed reply as it arrives.

import { api, problem } from "./api.js";
import { els, state } from "./state.js";

export function renderMarkdown(text) {
  // marked turns Markdown into HTML; DOMPurify strips anything that could run script.
  return DOMPurify.sanitize(marked.parse(text));
}

// Links in replies open in a new tab, so the chat stays put.
DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  // An image from another site loads the moment the reply shows, with no click:
  // a prompt-injected reply could put private data in its address. Show a link instead.
  if (node.tagName === "IMG") {
    const src = node.getAttribute("src") || "";
    if (!src.startsWith("/") || src.startsWith("//")) {
      const link = document.createElement("a");
      link.href = src;
      link.textContent = node.getAttribute("alt") || "image";
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      node.replaceWith(link);
      return;
    }
  }
  if (node.tagName === "A") {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
});

export function scrollToBottom() {
  els.messages.scrollTop = els.messages.scrollHeight;
}

export function clearMessages() {
  els.messages.querySelectorAll(".msg").forEach((m) => m.remove());
  els.empty.hidden = false;
}

// Adds a message to the page. Assistant messages get a list of tool steps above the text.
export function addMessage(role, text = "", steps = [], attachments = []) {
  els.empty.hidden = true;
  const msg = document.createElement("div");
  msg.className = `msg ${role}`;
  if (attachments.length) msg.append(renderAttachments(attachments));
  const stepList = document.createElement("div");
  stepList.className = "steps";
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  // fixmyslop-ignore[sec/raw-html] renderMarkdown returns DOMPurify-sanitized HTML
  if (role === "assistant") bubble.innerHTML = renderMarkdown(text);
  else bubble.textContent = text;
  msg.append(stepList, bubble);
  if (!text && role === "user") bubble.remove();  // a message that is only files
  els.messages.append(msg);
  steps.forEach((step) => {
    const el = addStep(stepList, step.label, step.status);
    if (step.card) addCard(el, step.card);
    if (step.image) showImage(el, `/api/uploads/${step.image}`);
  });
  scrollToBottom();
  return { msg, stepList, bubble };
}

// Images as thumbnails, documents as named chips; both open the file.
function renderAttachments(attachments) {
  const box = document.createElement("div");
  box.className = "attachments";
  for (const file of attachments) {
    const link = document.createElement("a");
    link.href = `/api/uploads/${file.id}`;
    link.target = "_blank";
    if (file.kind === "image") {
      const img = document.createElement("img");
      img.src = link.href;
      img.alt = file.name;
      link.className = "thumb";
      link.append(img);
    } else {
      link.className = "file-chip";
      link.textContent = file.name;
    }
    box.append(link);
  }
  return box;
}

const STEP_ICONS = { running: "", done: "✓", declined: "✕", error: "!", stopped: "■" };

function addStep(stepList, label, status = "running") {
  const step = document.createElement("div");
  step.className = "step";
  const icon = document.createElement("span");
  icon.className = "step-icon";
  const text = document.createElement("span");
  text.textContent = label;
  step.append(icon, text);
  stepList.append(step);
  setStepStatus(step, status);
  return step;
}

function setStepStatus(step, status) {
  step.dataset.status = status;
  step.querySelector(".step-icon").textContent = STEP_ICONS[status] ?? "";
}

// The action's arguments, one per line, so a file's content or an email body
// reads the way it will be written (not as escaped JSON).
function describeArgs(args) {
  return Object.entries(args)
    .map(([key, value]) => {
      if (typeof value !== "string") return `${key}: ${JSON.stringify(value)}`;
      return value.includes("\n") ? `${key}:\n${value}` : `${key}: ${value}`;
    })
    .join("\n");
}

// What the assistant saw, under the step that took it. Live, it arrives as
// base64; screenshots kept with the chat load from their saved file.
function addScreenshot(step, base64) {
  // A blob URL, not a data: URL: browsers refuse to open data: URLs in a new tab.
  const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
  showImage(step, URL.createObjectURL(new Blob([bytes], { type: "image/jpeg" })));
}

function showImage(step, url) {
  const link = document.createElement("a");
  link.className = "step-shot";
  link.href = url;
  link.target = "_blank";
  const img = document.createElement("img");
  img.src = link.href;
  img.alt = "What the assistant saw";
  link.append(img);
  step.after(link);
  scrollToBottom();
}

// Something a tool put in the chat for the user, kept with the message.
// For now that's a map: a Google Maps Embed of a place or a route.
function addCard(step, card) {
  if (card.kind !== "map" || !state.me?.maps_key) return;
  const params = new URLSearchParams({ key: state.me.maps_key });
  let mode = "place";
  if (card.origin) {
    mode = "directions";
    params.set("origin", card.origin);
    params.set("destination", card.destination);
    params.set("mode", card.travel);
  } else {
    params.set("q", card.place);
  }
  const map = document.createElement("iframe");
  map.className = "map-card";
  map.src = `https://www.google.com/maps/embed/v1/${mode}?${params}`;
  map.title = card.place || `Route to ${card.destination}`;
  map.loading = "lazy";
  map.referrerPolicy = "no-referrer-when-downgrade";  // Google checks the key against the site
  map.allowFullscreen = true;
  step.after(map);
  scrollToBottom();
}

// A card asking the user to approve one action; resolves the server's wait.
function addApproval(stepList, event) {
  const card = document.createElement("div");
  card.className = "approval";
  const question = document.createElement("p");
  question.textContent = `Allow: ${event.label}?`;
  const details = document.createElement("pre");
  details.textContent = describeArgs(event.args);
  const buttons = document.createElement("div");
  buttons.className = "approval-buttons";

  for (const [label, approved] of [["Allow", true], ["Deny", false]]) {
    const btn = document.createElement("button");
    btn.textContent = label;
    btn.className = approved ? "primary" : "";
    btn.onclick = async () => {
      buttons.querySelectorAll("button").forEach((b) => (b.disabled = true));
      try {
        await api(`/api/approvals/${event.id}`, {
          method: "POST",
          body: JSON.stringify({ approved }),
        });
        card.remove();  // the answer arrived
      } catch (err) {
        // 404: the question is no longer open (it timed out, or the reply ended).
        if (err.status === 404) return card.remove();
        // Not delivered: the question stays, so the answer can be given again.
        question.textContent = `Allow: ${event.label}? (${problem(err, "Your answer didn't arrive. Try again.")})`;
        buttons.querySelectorAll("button").forEach((b) => (b.disabled = false));
      }
    };
    buttons.append(btn);
  }
  card.append(question, details, buttons);
  stepList.append(card);
  scrollToBottom();
}

// "Thinking…" shows whenever the model is working but has nothing on screen yet:
// before the first word, and between a finished tool step and the next one.
function setThinking(msg, on, text = "Thinking…") {
  let el = msg.querySelector(".thinking");
  if (on && !el) {
    el = document.createElement("div");
    el.className = "thinking";
    msg.querySelector(".bubble").before(el);
  }
  if (on) el.textContent = text;
  else el?.remove();
}

export function showWaiting(reply) {
  setThinking(reply.msg, true);
}

// The user pressed Stop: keep what was written, and end whatever was mid-flight.
export function showStopped({ msg, stepList, bubble }) {
  setThinking(msg, false);
  stepList.querySelectorAll(".approval").forEach((card) => card.remove());
  stepList.querySelectorAll('.step[data-status="running"], .step[data-status="waiting"]')
    .forEach((step) => setStepStatus(step, "stopped"));
  if (!bubble.textContent) bubble.textContent = "Stopped.";
}

// Reads Server-Sent Events off the response and paints the reply as it grows.
export async function readStream(resp, { msg, stepList, bubble }, { onTitle, onComputer } = {}) {
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let reply = "";
  let step = null;  // the tool step currently running

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    // Events end with a blank line; keep any unfinished tail for the next read.
    const parts = buffer.split("\n\n");
    buffer = parts.pop();

    for (const part of parts) {
      if (!part.startsWith("data: ")) continue;
      const event = JSON.parse(part.slice(6));

      if (event.type === "queued") {
        setThinking(msg, true, "Lots of people are chatting right now, you're next in line…");
      } else if (event.type === "token") {
        setThinking(msg, false);
        reply += event.text;
        // fixmyslop-ignore[sec/raw-html] renderMarkdown returns DOMPurify-sanitized HTML
        bubble.innerHTML = renderMarkdown(reply);
        scrollToBottom();
      } else if (event.type === "tool_start") {
        setThinking(msg, false);
        step = addStep(stepList, event.label);
        if (event.computer) onComputer?.();
      } else if (event.type === "approval") {
        setStepStatus(step, "waiting");
        addApproval(stepList, event);
      } else if (event.type === "tool_end") {
        setStepStatus(step, event.status);
        if (event.image) addScreenshot(step, event.image);
        if (event.card) addCard(step, event.card);
        setThinking(msg, true);  // the model reads the result next
      } else if (event.type === "done") {
        setThinking(msg, false);
        if (!reply) bubble.remove();  // only tool steps, no text
        onTitle?.(event.title);
      } else if (event.type === "error") {
        setThinking(msg, false);
        msg.className = "msg error";
        bubble.textContent = event.message;
      }
    }
  }
  setThinking(msg, false);
}
