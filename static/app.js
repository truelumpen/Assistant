// The chat page: sidebar of chats, message list, composer, streamed replies.

const $ = (id) => document.getElementById(id);
const els = {
  sidebar: $("sidebar"), scrim: $("scrim"), menu: $("menu"),
  chatList: $("chat-list"), newChat: $("new-chat"),
  avatar: $("avatar"), accountName: $("account-name"), logout: $("logout"),
  settings: $("settings"), openSettings: $("open-settings"), closeSettings: $("close-settings"),
  memoryList: $("memory-list"),
  title: $("chat-title"), messages: $("messages"), empty: $("empty"),
  composer: $("composer"), input: $("input"), send: $("send"),
  pending: $("pending"), attach: $("attach"), fileInput: $("file-input"), mic: $("mic"),
};

const state = {
  chats: [],          // [{id, title}], newest first
  currentId: null,    // null = a new chat that is not saved until the first message
  replying: false,    // true while a reply streams in
  me: null,           // the logged-in user, from /api/me
  pending: [],        // files picked for the next message: {id, name, kind, uploading}
};

// ---------- API ----------

async function api(path, options = {}) {
  // JSON bodies get a JSON header; FormData (file uploads) sets its own.
  const headers = typeof options.body === "string" ? { "Content-Type": "application/json" } : {};
  const resp = await fetch(path, { headers, ...options });
  if (resp.status === 401) {
    location.href = "/login";
    throw new Error("Not logged in");
  }
  return resp;
}

// ---------- Rendering ----------

function renderMarkdown(text) {
  // marked turns Markdown into HTML; DOMPurify strips anything that could run script.
  return DOMPurify.sanitize(marked.parse(text));
}

// Links in replies open in a new tab, so the chat stays put.
DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A") {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
});

// Adds a message to the page. Assistant messages get a list of tool steps above the text.
function addMessage(role, text = "", steps = [], attachments = []) {
  els.empty.hidden = true;
  const msg = document.createElement("div");
  msg.className = `msg ${role}`;
  if (attachments.length) msg.append(renderAttachments(attachments));
  const stepList = document.createElement("div");
  stepList.className = "steps";
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  if (role === "assistant") bubble.innerHTML = renderMarkdown(text);
  else bubble.textContent = text;
  msg.append(stepList, bubble);
  if (!text && role === "user") bubble.remove();  // a message that is only files
  els.messages.append(msg);
  steps.forEach((step) => addStep(stepList, step.label, step.status));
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

const STEP_ICONS = { running: "", done: "✓", declined: "✕", error: "!" };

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

// A card asking the user to approve one action; resolves the server's wait.
function addApproval(stepList, event) {
  const card = document.createElement("div");
  card.className = "approval";
  const question = document.createElement("p");
  question.textContent = `Allow: ${event.label}?`;
  const details = document.createElement("pre");
  details.textContent = JSON.stringify(event.args, null, 2);
  const buttons = document.createElement("div");
  buttons.className = "approval-buttons";

  for (const [label, approved] of [["Allow", true], ["Deny", false]]) {
    const btn = document.createElement("button");
    btn.textContent = label;
    btn.className = approved ? "primary" : "";
    btn.onclick = async () => {
      card.remove();
      await api(`/api/approvals/${event.id}`, {
        method: "POST",
        body: JSON.stringify({ approved }),
      });
    };
    buttons.append(btn);
  }
  card.append(question, details, buttons);
  stepList.append(card);
  scrollToBottom();
}

function scrollToBottom() {
  els.messages.scrollTop = els.messages.scrollHeight;
}

function clearMessages() {
  els.messages.querySelectorAll(".msg").forEach((m) => m.remove());
  els.empty.hidden = false;
}

function renderChatList() {
  els.chatList.replaceChildren(
    ...state.chats.map((chat) => {
      const item = document.createElement("div");
      item.className = "chat-item" + (chat.id === state.currentId ? " active" : "");

      const open = document.createElement("button");
      open.className = "open";
      open.textContent = chat.title || "New chat";
      open.onclick = () => openChat(chat.id);

      const del = document.createElement("button");
      del.className = "delete";
      del.textContent = "✕";
      del.setAttribute("aria-label", "Delete chat");
      del.onclick = () => deleteChat(chat.id);

      item.append(open, del);
      return item;
    })
  );
  const current = state.chats.find((c) => c.id === state.currentId);
  els.title.textContent = current?.title || "Assistant";
}

// ---------- Actions ----------

async function loadChats() {
  state.chats = await (await api("/api/chats")).json();
  renderChatList();
}

async function openChat(id) {
  if (state.replying) return;
  state.currentId = id;
  renderChatList();
  closeSidebar();
  clearMessages();
  const messages = await (await api(`/api/chats/${id}/messages`)).json();
  messages.forEach((m) => addMessage(m.role, m.content, m.steps, m.attachments));
}

function newChat() {
  if (state.replying) return;
  state.currentId = null;
  renderChatList();
  clearMessages();
  closeSidebar();
  els.input.focus();
}

async function deleteChat(id) {
  if (state.replying || !confirm("Delete this chat?")) return;
  await api(`/api/chats/${id}`, { method: "DELETE" });
  state.chats = state.chats.filter((c) => c.id !== id);
  if (state.currentId === id) newChat();
  else renderChatList();
}

async function sendMessage(text, attachments) {
  state.replying = true;
  updateSendButton();

  // A new chat is saved only once it has a first message.
  if (state.currentId === null) {
    const chat = await (await api("/api/chats", { method: "POST" })).json();
    state.chats.unshift(chat);
    state.currentId = chat.id;
    renderChatList();
  }

  addMessage("user", text, [], attachments);
  const reply = addMessage("assistant");
  const bubble = reply.bubble;
  bubble.innerHTML = TYPING;

  try {
    const resp = await api(`/api/chats/${state.currentId}/messages`, {
      method: "POST",
      body: JSON.stringify({ content: text, attachments: attachments.map((f) => f.id) }),
    });
    if (!resp.ok) {
      const { detail } = await resp.json();
      bubble.parentElement.className = "msg notice";
      bubble.textContent = typeof detail === "string" ? detail : "Something went wrong.";
      return;
    }
    await readStream(resp, reply);
  } catch (err) {
    bubble.parentElement.className = "msg error";
    bubble.textContent = "Connection lost. Please try again.";
  } finally {
    state.replying = false;
    updateSendButton();
  }
}

const TYPING = '<div class="typing"><span></span><span></span><span></span></div>';

// Reads Server-Sent Events off the response and paints the reply as it grows.
async function readStream(resp, { msg, stepList, bubble }) {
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
        if (!reply) bubble.innerHTML = '<span class="muted">Lots of people are chatting right now, you\'re next in line…</span>';
      } else if (event.type === "token") {
        reply += event.text;
        bubble.innerHTML = renderMarkdown(reply);
        scrollToBottom();
      } else if (event.type === "tool_start") {
        step = addStep(stepList, event.label);
        if (!reply) bubble.innerHTML = TYPING;
      } else if (event.type === "approval") {
        setStepStatus(step, "waiting");
        addApproval(stepList, event);
      } else if (event.type === "tool_end") {
        setStepStatus(step, event.status);
      } else if (event.type === "done") {
        if (!reply) bubble.remove();  // only tool steps, no text
        const chat = state.chats.find((c) => c.id === state.currentId);
        if (chat && !chat.title) {
          chat.title = event.title;
          renderChatList();
        }
      } else if (event.type === "error") {
        msg.className = "msg error";
        bubble.textContent = event.message;
      }
    }
  }
}

// ---------- Composer ----------

function updateSendButton() {
  const uploading = state.pending.some((f) => f.uploading);
  const empty = !els.input.value.trim() && !state.pending.length;
  els.send.disabled = state.replying || uploading || empty;
}

function autoGrow() {
  els.input.style.height = "auto";
  els.input.style.height = els.input.scrollHeight + "px";
}

els.composer.addEventListener("submit", (e) => {
  e.preventDefault();
  if (els.send.disabled) return;
  const text = els.input.value.trim();
  const attachments = state.pending;
  state.pending = [];
  renderPending();
  els.input.value = "";
  autoGrow();
  sendMessage(text, attachments);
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
    const { detail } = await resp.json();
    state.pending = state.pending.filter((f) => f !== entry);
    alert(typeof detail === "string" ? detail : `Couldn't upload ${file.name}.`);
  }
  renderPending();
}

els.attach.onclick = () => els.fileInput.click();
els.fileInput.onchange = () => {
  [...els.fileInput.files].forEach(uploadFile);
  els.fileInput.value = "";  // so picking the same file again still fires
};

// ---------- Voice input ----------

let recorder = null;

els.mic.onclick = async () => {
  if (recorder) {
    recorder.stop();  // the onstop handler below sends the clip
    return;
  }
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch {
    alert("Microphone access is blocked. Allow it in your browser to use voice input.");
    return;
  }
  const chunks = [];
  recorder = new MediaRecorder(stream);
  recorder.ondataavailable = (e) => chunks.push(e.data);
  recorder.onstop = async () => {
    stream.getTracks().forEach((track) => track.stop());  // turns off the mic indicator
    recorder = null;
    els.mic.className = "tool-btn transcribing";

    const form = new FormData();
    form.append("audio", new Blob(chunks, { type: chunks[0]?.type }), "clip");
    const resp = await api("/api/transcribe", { method: "POST", body: form });
    els.mic.className = "tool-btn";
    if (!resp.ok) return alert("Couldn't understand that recording.");

    // The text goes into the box, not straight to the chat, so it can be checked first.
    const { text } = await resp.json();
    els.input.value = [els.input.value.trim(), text].filter(Boolean).join(" ");
    autoGrow();
    updateSendButton();
    els.input.focus();
  };
  recorder.start();
  els.mic.className = "tool-btn recording";
};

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

// ---------- Sidebar (drawer on mobile) ----------

function closeSidebar() {
  els.sidebar.classList.remove("open");
}
els.menu.onclick = () => els.sidebar.classList.add("open");
els.scrim.onclick = closeSidebar;
els.newChat.onclick = newChat;

// ---------- Settings ----------

async function openSettings() {
  const access = state.me.full_access ? "full" : "ask";
  document.querySelector(`input[name="access"][value="${access}"]`).checked = true;
  els.memoryList.replaceChildren();
  els.settings.showModal();
  closeSidebar();

  const memories = await (await api("/api/memories")).json();
  if (!memories.length) {
    const li = document.createElement("li");
    li.className = "muted";
    li.textContent = "Nothing yet. Tell it about yourself and it will remember.";
    els.memoryList.append(li);
  }
  for (const memory of memories) {
    const li = document.createElement("li");
    const fact = document.createElement("span");
    fact.textContent = memory.fact;
    const del = document.createElement("button");
    del.className = "link-btn";
    del.textContent = "Forget";
    del.onclick = async () => {
      await api(`/api/memories/${memory.id}`, { method: "DELETE" });
      li.remove();
    };
    li.append(fact, del);
    els.memoryList.append(li);
  }
}

document.querySelectorAll('input[name="access"]').forEach((radio) => {
  radio.onchange = async () => {
    const full_access = radio.value === "full";
    await api("/api/settings", { method: "PUT", body: JSON.stringify({ full_access }) });
    state.me.full_access = full_access;
  };
});

els.openSettings.onclick = openSettings;
els.closeSettings.onclick = () => els.settings.close();
// Clicking the dark backdrop around the dialog closes it.
els.settings.onclick = (e) => { if (e.target === els.settings) els.settings.close(); };

els.logout.onclick = async () => {
  await api("/auth/logout", { method: "POST" });
  location.href = "/login";
};

// ---------- Start ----------

(async function start() {
  const me = (state.me = await (await api("/api/me")).json());
  els.accountName.textContent = me.name;
  if (me.picture) els.avatar.src = me.picture;
  else els.avatar.hidden = true;
  updateSendButton();
  await loadChats();
})();
