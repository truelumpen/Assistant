// The sidebar: the list of chats, opening, starting and deleting them.

import { api } from "./api.js";
import { addMessage, clearMessages } from "./messages.js";
import { els, state } from "./state.js";

export function renderChatList() {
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

export async function loadChats() {
  state.chats = await (await api("/api/chats")).json();
  renderChatList();
}

export async function openChat(id) {
  if (state.replying) return;
  state.currentId = id;
  renderChatList();
  closeSidebar();
  clearMessages();
  const messages = await (await api(`/api/chats/${id}/messages`)).json();
  messages.forEach((m) => addMessage(m.role, m.content, m.steps, m.attachments));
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
  await api(`/api/chats/${id}`, { method: "DELETE" });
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
