// The chat page: sidebar of chats, message list, composer, streamed replies.

const $ = (id) => document.getElementById(id);
const els = {
  sidebar: $("sidebar"), scrim: $("scrim"), menu: $("menu"),
  chatList: $("chat-list"), newChat: $("new-chat"),
  avatar: $("avatar"), accountName: $("account-name"), logout: $("logout"),
  title: $("chat-title"), messages: $("messages"), empty: $("empty"),
  composer: $("composer"), input: $("input"), send: $("send"),
};

const state = {
  chats: [],          // [{id, title}], newest first
  currentId: null,    // null = a new chat that is not saved until the first message
  replying: false,    // true while a reply streams in
};

// ---------- API ----------

async function api(path, options = {}) {
  const resp = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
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

function addMessage(role, text = "") {
  els.empty.hidden = true;
  const msg = document.createElement("div");
  msg.className = `msg ${role}`;
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  if (role === "assistant") bubble.innerHTML = renderMarkdown(text);
  else bubble.textContent = text;
  msg.append(bubble);
  els.messages.append(msg);
  scrollToBottom();
  return bubble;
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
  messages.forEach((m) => addMessage(m.role, m.content));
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

async function sendMessage(text) {
  state.replying = true;
  updateSendButton();

  // A new chat is saved only once it has a first message.
  if (state.currentId === null) {
    const chat = await (await api("/api/chats", { method: "POST" })).json();
    state.chats.unshift(chat);
    state.currentId = chat.id;
    renderChatList();
  }

  addMessage("user", text);
  const bubble = addMessage("assistant");
  bubble.innerHTML = '<div class="typing"><span></span><span></span><span></span></div>';

  try {
    const resp = await api(`/api/chats/${state.currentId}/messages`, {
      method: "POST",
      body: JSON.stringify({ content: text }),
    });
    if (!resp.ok) {
      const { detail } = await resp.json();
      bubble.parentElement.className = "msg notice";
      bubble.textContent = typeof detail === "string" ? detail : "Something went wrong.";
      return;
    }
    await readStream(resp, bubble);
  } catch (err) {
    bubble.parentElement.className = "msg error";
    bubble.textContent = "Connection lost. Please try again.";
  } finally {
    state.replying = false;
    updateSendButton();
  }
}

// Reads Server-Sent Events off the response and paints the reply as it grows.
async function readStream(resp, bubble) {
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let reply = "";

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
        bubble.innerHTML = '<span class="muted">Lots of people are chatting right now, you\'re next in line…</span>';
      } else if (event.type === "token") {
        reply += event.text;
        bubble.innerHTML = renderMarkdown(reply);
        scrollToBottom();
      } else if (event.type === "done") {
        const chat = state.chats.find((c) => c.id === state.currentId);
        if (chat && !chat.title) {
          chat.title = event.title;
          renderChatList();
        }
      } else if (event.type === "error") {
        bubble.parentElement.className = "msg error";
        bubble.textContent = event.message;
      }
    }
  }
}

// ---------- Composer ----------

function updateSendButton() {
  els.send.disabled = state.replying || !els.input.value.trim();
}

function autoGrow() {
  els.input.style.height = "auto";
  els.input.style.height = els.input.scrollHeight + "px";
}

els.composer.addEventListener("submit", (e) => {
  e.preventDefault();
  const text = els.input.value.trim();
  if (!text || state.replying) return;
  els.input.value = "";
  autoGrow();
  sendMessage(text);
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

// ---------- Sidebar (drawer on mobile) ----------

function closeSidebar() {
  els.sidebar.classList.remove("open");
}
els.menu.onclick = () => els.sidebar.classList.add("open");
els.scrim.onclick = closeSidebar;
els.newChat.onclick = newChat;

els.logout.onclick = async () => {
  await api("/auth/logout", { method: "POST" });
  location.href = "/login";
};

// ---------- Start ----------

(async function start() {
  const me = await (await api("/api/me")).json();
  els.accountName.textContent = me.name;
  if (me.picture) els.avatar.src = me.picture;
  else els.avatar.hidden = true;
  updateSendButton();
  await loadChats();
})();
