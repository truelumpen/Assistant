// Scheduled tasks run on the server and leave a new chat. While the page is open,
// look for new ones every minute (and when the tab comes back) and say so:
// a toast here, and a system notification if the tab is hidden and the user allowed them.

import { api } from "./api.js";
import { openChat, renderChatList } from "./chats.js";
import { toast } from "./plugins.js";
import { state } from "./state.js";

async function check() {
  if (state.replying) return;
  const known = new Set(state.chats.map((c) => c.id));
  const chats = await (await api("/api/chats")).json();
  const fresh = chats.filter((c) => !known.has(c.id) && c.title?.startsWith("⏰"));
  if (!fresh.length) return;
  state.chats = chats;
  renderChatList();
  for (const chat of fresh) {
    const messages = await (await api(`/api/chats/${chat.id}/messages`)).json();
    const answer = messages.at(-1)?.content || chat.title;
    toast(answer.length > 120 ? answer.slice(0, 117) + "…" : answer);
    if (document.hidden && "Notification" in window && Notification.permission === "granted") {
      const note = new Notification("Assistant", { body: answer, tag: `chat-${chat.id}` });
      note.onclick = () => {
        window.focus();
        openChat(chat.id);
      };
    }
  }
}

export function watchScheduled() {
  setInterval(check, 60_000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) check();
  });
}
