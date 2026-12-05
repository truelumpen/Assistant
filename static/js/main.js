// Entry point: loads every part of the page, then fills in the user and their chats.

import { api } from "./api.js";
import { loadChats } from "./chats.js";
import { updateSendButton } from "./composer.js";
import { els, state } from "./state.js";
import { refreshComputerButton } from "./computer.js";
import { handleReturnFromConnect } from "./plugins.js";
import "./settings.js";
import "./voice.js";

const me = (state.me = await (await api("/api/me")).json());
els.accountName.textContent = me.name;
if (me.picture) els.avatar.src = me.picture;
else els.avatar.hidden = true;
updateSendButton();
await loadChats();
handleReturnFromConnect();
refreshComputerButton();
