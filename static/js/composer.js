// The message box: typing, attaching files, and sending.

import { api, errorMessage } from "./api.js";
import { ensureChat, setTitle } from "./chats.js";
import { addMessage, readStream, showStopped, showWaiting } from "./messages.js";
import { els, state } from "./state.js";

export function updateSendButton() {
  const uploading = state.pending.some((f) => f.uploading);
  const empty = !els.input.value.trim() && !state.pending.length;
  // While a reply streams the same button stops it, so it must stay clickable.
  els.send.disabled = !state.replying && (uploading || empty);
}

export function autoGrow() {
  els.input.style.height = "auto";
  els.input.style.height = els.input.scrollHeight + "px";
}

function setReplying(on) {
  state.replying = on;
  document.body.classList.toggle("replying", on);
  els.send.textContent = on ? "■" : "↑";
  els.send.title = on ? "Stop now" : "";
  els.send.setAttribute("aria-label", on ? "Stop now" : "Send");
  updateSendButton();
}

// Closing the connection is the stop signal: the server ends the reply when its
// reader goes away, and saves what was written so far.
let stopper = null;

// Hooks other modules can set, e.g. the computer view opening when the agent browses.
export const hooks = { onComputer: null };

async function sendMessage(text, attachments) {
  setReplying(true);
  const chatId = await ensureChat();

  addMessage("user", text, [], attachments);
  const reply = addMessage("assistant");
  showWaiting(reply);

  stopper = new AbortController();
  try {
    const resp = await api(`/api/chats/${chatId}/messages`, {
      method: "POST",
      signal: stopper.signal,
      body: JSON.stringify({ content: text, attachments: attachments.map((f) => f.id) }),
    });
    if (!resp.ok) {
      reply.msg.querySelector(".thinking")?.remove();
      reply.msg.className = "msg notice";
      reply.bubble.textContent = await errorMessage(resp);
      return;
    }
    await readStream(resp, reply, { onTitle: setTitle, onComputer: hooks.onComputer });
  } catch {
    if (stopper.signal.aborted) {
      showStopped(reply);
    } else {
      reply.msg.querySelector(".thinking")?.remove();
      reply.msg.className = "msg error";
      reply.bubble.textContent = "Connection lost. Please try again.";
    }
  } finally {
    setReplying(false);
  }
}

els.composer.addEventListener("submit", (e) => {
  e.preventDefault();
  if (state.replying || els.send.disabled) return;  // Enter must not stop a reply by accident
  const text = els.input.value.trim();
  const attachments = state.pending;
  state.pending = [];
  renderPending();
  els.input.value = "";
  autoGrow();
  sendMessage(text, attachments);
});

els.send.addEventListener("click", (e) => {
  if (!state.replying) return;
  e.preventDefault();
  stopper?.abort();
});

els.input.addEventListener("input", () => {
  autoGrow();
  updateSendButton();
});

// Enter sends, Shift+Enter makes a new line. On phones Enter always makes a new line.
els.input.addEventListener("keydown", (e) => {
  const touch = matchMedia("(pointer: coarse)").matches;
  if (e.key === "Enter" && !e.shiftKey && !touch && !e.isComposing) {
    e.preventDefault();
    els.composer.requestSubmit();
  }
});

// ---------- Attachments ----------

function renderPending() {
  els.pending.replaceChildren(
    ...state.pending.map((file) => {
      const chip = document.createElement("span");
      chip.className = "file-chip" + (file.uploading ? " uploading" : "");
      chip.textContent = file.name;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "✕";
      remove.setAttribute("aria-label", `Remove ${file.name}`);
      remove.onclick = () => {
        state.pending = state.pending.filter((f) => f !== file);
        renderPending();
      };
      chip.append(remove);
      return chip;
    })
  );
  updateSendButton();
}

async function uploadFile(file) {
  const entry = { name: file.name, uploading: true };
  state.pending.push(entry);
  renderPending();

  const form = new FormData();
  form.append("file", file);
  const resp = await api("/api/uploads", { method: "POST", body: form });
  if (resp.ok) {
    Object.assign(entry, await resp.json(), { uploading: false });
  } else {
    state.pending = state.pending.filter((f) => f !== entry);
    alert(await errorMessage(resp, `Couldn't upload ${file.name}.`));
  }
  renderPending();
}

els.attach.onclick = () => els.fileInput.click();
els.fileInput.onchange = () => {
  [...els.fileInput.files].forEach(uploadFile);
  els.fileInput.value = "";  // so picking the same file again still fires
};
