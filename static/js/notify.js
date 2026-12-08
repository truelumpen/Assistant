// Scheduled tasks run on the server and reply in the chat they were asked in (or a
// new one if that chat is gone). While the page is open, look for new replies every
// minute (and when the tab comes back) and say so: a toast here, and a system
// notification if the tab is hidden and the user allowed them.

import { api } from "./api.js";
import { openChat, renderChatList } from "./chats.js";
import { toast } from "./plugins.js";
import { state } from "./state.js";

let cursor = null; // the newest message id already accounted for

async function check() {
  if (state.replying) return;
  const query = cursor === null ? "" : `?after=${cursor}`;
  const { cursor: next, replies } = await (await api(`/api/scheduled-replies${query}`)).json();
  cursor = next;
  if (!replies.length) return;
  state.chats = await (await api("/api/chats")).json();
  renderChatList();
  for (const reply of replies) {
    if (reply.chat_id === state.currentId) openChat(reply.chat_id); // show it where it landed
    const answer = reply.content || "Scheduled task done.";
    toast(answer.length > 120 ? answer.slice(0, 117) + "…" : answer);
    if (document.hidden && "Notification" in window && Notification.permission === "granted") {
      const note = new Notification("Assistant", { body: answer, tag: `chat-${reply.chat_id}` });
      note.onclick = () => {
        window.focus();
        openChat(reply.chat_id);
      };
    }
  }
}

export function watchScheduled() {
  check(); // sets the starting point: only replies from now on are announced
  setInterval(check, 60_000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) check();
  });
}
