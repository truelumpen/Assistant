// Entry point: loads every part of the page, then fills in the user and their chats.

import { api } from "./api.js";
import { loadChats, openChat } from "./chats.js";
import { showReasoning, updateSendButton } from "./composer.js";
import { els, state } from "./state.js";
import "./computer.js";
import { startMini } from "./mini.js";
import { watchScheduled } from "./notify.js";
import { handleReturnFromConnect } from "./plugins.js";
import { saveSettings } from "./settings.js";
import "./examples.js";
import "./voice.js";

const me = (state.me = await (await api("/api/me")).json());
els.accountName.textContent = me.name;
if (me.picture) els.avatar.src = me.picture;
else els.avatar.hidden = true;
updateSendButton();
showReasoning();
// Reminders run on the user's clock: keep their timezone up to date (it changes when they travel).
const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
if (timezone && timezone !== me.timezone) {
  // Nothing for the user to do if this fails: the old timezone stays, and the next visit tries again.
  saveSettings({ timezone }).catch((err) => console.warn("Couldn't save the timezone:", err));
}
await loadChats();
// "?chat=12" opens that chat (the mini window uses it).
const chatId = Number(new URLSearchParams(location.search).get("chat"));
if (state.chats.some((c) => c.id === chatId)) await openChat(chatId);
startMini();
handleReturnFromConnect();
watchScheduled();
