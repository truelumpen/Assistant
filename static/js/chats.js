// The sidebar: the list of chats, opening, starting and deleting them.

import { api, problem } from "./api.js";
import { addMessage, clearMessages } from "./messages.js";
import { toast } from "./plugins.js";
import { els, state } from "./state.js";

export function renderChatList() {
  const current = state.chats.find((c) => c.id === state.currentId);
  els.title.textContent = current?.title || "Assistant";
  if (els.search.value.trim()) return; // search results stay until the search is cleared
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
}

export async function loadChats() {
  state.chats = await (await api("/api/chats")).json();
  renderChatList();
}

export async function openChat(id) {
  if (state.replying) return;
  els.search.value = "";
  state.currentId = id;
  renderChatList();
  closeSidebar();
  clearMessages();
  try {
    const messages = await (await api(`/api/chats/${id}/messages`)).json();
    messages.forEach((m) => addMessage(m.role, m.content, m.steps, m.attachments));
  } catch (err) {
    toast(problem(err, "Couldn't open that chat."));
  }
}

export function newChat() {
  if (state.replying) return;
  state.currentId = null;
  renderChatList();
  clearMessages();
  closeSidebar();
  els.input.focus();
}

async function deleteChat(id) {
  if (state.replying || !confirm("Delete this chat?")) return;
  try {
    await api(`/api/chats/${id}`, { method: "DELETE" });
  } catch (err) {
    return toast(problem(err, "The chat wasn't deleted."));  // and it stays in the list
  }
  state.chats = state.chats.filter((c) => c.id !== id);
  if (state.currentId === id) newChat();
  else renderChatList();
}

// A new chat is saved only once it has a first message.
export async function ensureChat() {
  if (state.currentId === null) {
    const chat = await (await api("/api/chats", { method: "POST" })).json();
    state.chats.unshift(chat);
    state.currentId = chat.id;
    renderChatList();
  }
  return state.currentId;
}

export function setTitle(title) {
  const chat = state.chats.find((c) => c.id === state.currentId);
  if (chat && !chat.title) {
    chat.title = title;
    renderChatList();
  }
}

export function closeSidebar() {
  els.sidebar.classList.remove("open");
}

els.menu.onclick = () => els.sidebar.classList.add("open");
els.scrim.onclick = closeSidebar;
els.newChat.onclick = newChat;

// ---------- Search ----------
// Titles and message text, on the server; results replace the list until cleared.

let searchTimer;
let searchSeq = 0;

els.search.addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(runSearch, 250);
});
els.search.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    els.search.value = "";
    renderChatList();
  }
});

async function runSearch() {
  const q = els.search.value.trim();
  if (!q) return renderChatList();
  const seq = ++searchSeq;
  let results;
  try {
    results = await (await api(`/api/search?q=${encodeURIComponent(q)}`)).json();
  } catch {
    return;  // the list stays as it was; the next keystroke searches again
  }
  if (seq !== searchSeq || els.search.value.trim() !== q) return; // a newer search is on its way
  if (!results.length) {
    const none = document.createElement("p");
    none.className = "search-none";
    none.textContent = "No chats found.";
    return els.chatList.replaceChildren(none);
  }
  els.chatList.replaceChildren(...results.map((r) => searchHit(r, q)));
}

function searchHit(result, q) {
  const item = document.createElement("div");
  item.className = "chat-item search-hit" + (result.id === state.currentId ? " active" : "");
  const open = document.createElement("button");
  open.className = "open";
  open.onclick = () => openChat(result.id);
  const title = document.createElement("span");
  title.className = "hit-title";
  title.append(...highlight(result.title || "New chat", q));
  open.append(title);
  if (result.snippet) {
    const text = document.createElement("span");
    text.className = "hit-text";
    text.append(...highlight(result.snippet, q));
    open.append(text);
  }
  item.append(open);
  return item;
}

// Text nodes with each match in a <mark>: built from nodes, never HTML, so chat text can't inject markup.
function highlight(text, q) {
  const parts = [];
  const lower = text.toLowerCase();
  const needle = q.toLowerCase();
  let from = 0;
  for (let at = lower.indexOf(needle); at >= 0; at = lower.indexOf(needle, from)) {
    parts.push(document.createTextNode(text.slice(from, at)));
    const mark = document.createElement("mark");
    mark.textContent = text.slice(at, at + q.length);
    parts.push(mark);
    from = at + q.length;
  }
  parts.push(document.createTextNode(text.slice(from)));
  return parts;
}

// ---------- Collapsing (wide screens) ----------

const layout = document.querySelector(".layout");

function setCollapsed(collapsed) {
  layout.classList.toggle("collapsed", collapsed);
  const label = collapsed ? "Open sidebar" : "Close sidebar";
  els.collapse.setAttribute("aria-label", label);
  els.collapse.title = label;
  localStorage.setItem("sidebar", collapsed ? "collapsed" : "open");
}

setCollapsed(localStorage.getItem("sidebar") === "collapsed");
els.collapse.onclick = () => setCollapsed(!layout.classList.contains("collapsed"));
// The search icon on the rail opens the sidebar, ready to type.
els.searchBox.addEventListener("click", () => {
  if (layout.classList.contains("collapsed")) {
    setCollapsed(false);
    els.search.focus();
  }
});
