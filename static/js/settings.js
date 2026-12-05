// The Settings dialog: the approval switch, saved memories, logging out, deleting the account.

import { api } from "./api.js";
import { closeSidebar } from "./chats.js";
import { els, state } from "./state.js";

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

els.deleteAccount.onclick = async () => {
  const sure = confirm(
    "Delete your account? All your chats, files, memories and connected plugins will be erased. This can't be undone."
  );
  if (!sure) return;
  await api("/api/me", { method: "DELETE" });
  location.href = "/login";
};
