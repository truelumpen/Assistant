// Entry point: loads every part of the page, then fills in the user and their chats.

import { api } from "./api.js";
import { loadChats, openChat } from "./chats.js";
import { updateSendButton } from "./composer.js";
import { els, state } from "./state.js";
import { refreshComputerButton } from "./computer.js";
import { startMini } from "./mini.js";
import { handleReturnFromConnect } from "./plugins.js";
import "./examples.js";
import "./settings.js";
import "./voice.js";

const me = (state.me = await (await api("/api/me")).json());
els.accountName.textContent = me.name;
if (me.picture) els.avatar.src = me.picture;
else els.avatar.hidden = true;
updateSendButton();
await loadChats();
// "?chat=12" opens that chat (the mini window uses it).
const chatId = Number(new URLSearchParams(location.search).get("chat"));
if (state.chats.some((c) => c.id === chatId)) await openChat(chatId);
startMini();
handleReturnFromConnect();
refreshComputerButton();
