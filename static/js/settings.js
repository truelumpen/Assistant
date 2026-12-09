// The Settings dialog: approvals, default prompt, scheduled tasks, theme, memories,
// logging out, deleting the account.

import { api } from "./api.js";
import { closeSidebar } from "./chats.js";
import { els, state } from "./state.js";

async function openSettings() {
  const access = state.me.full_access ? "full" : "ask";
  document.querySelector(`input[name="access"][value="${access}"]`).checked = true;
  const reasoning = state.me.reasoning ? "complex" : "fast";
  document.querySelector(`input[name="reasoning"][value="${reasoning}"]`).checked = true;
  document.querySelector(`input[name="theme"][value="${theme()}"]`).checked = true;
  els.defaultPrompt.value = state.me.default_prompt || "";
  els.promptSaved.hidden = true;
  els.notify.hidden = !("Notification" in window) || Notification.permission !== "default";
  els.memoryList.replaceChildren();
  els.taskList.replaceChildren();
  document.getElementById("account-email").textContent = `Signed in as ${state.me.email}`;
  showTab("general");
  els.settings.showModal();
  closeSidebar();

  const [tasks, memories] = await Promise.all([
    api("/api/tasks").then((r) => r.json()),
    api("/api/memories").then((r) => r.json()),
  ]);
  fillList(els.taskList, tasks, "Nothing scheduled.", (t) => `${t.task} · ${t.when}, ${t.repeat}`, "Cancel",
    (t) => api(`/api/tasks/${t.id}`, { method: "DELETE" }));
  fillList(els.memoryList, memories, "Nothing yet. Tell it about yourself and it will remember.",
    (m) => m.fact, "Forget", (m) => api(`/api/memories/${m.id}`, { method: "DELETE" }));
}

// Tabs down the side (across the top on a phone), each with one panel.
const tabs = els.settings.querySelectorAll('[role="tab"]');

function showTab(name) {
  tabs.forEach((t) => t.setAttribute("aria-selected", String(t.dataset.tab === name)));
  els.settings.querySelectorAll(".settings-panel").forEach((p) => (p.hidden = p.dataset.panel !== name));
}

tabs.forEach((t) => (t.onclick = () => showTab(t.dataset.tab)));

// A list of items, each with a button that removes it.
function fillList(list, items, emptyText, text, action, remove) {
  if (!items.length) {
    const li = document.createElement("li");
    li.className = "muted";
    li.textContent = emptyText;
    list.append(li);
  }
  for (const item of items) {
    const li = document.createElement("li");
    const span = document.createElement("span");
    span.textContent = text(item);
    const button = document.createElement("button");
    button.className = "link-btn";
    button.textContent = action;
    button.onclick = async () => {
      await remove(item);
      li.remove();
    };
    li.append(span, button);
    list.append(li);
  }
}

export async function saveSettings(changes) {
  await api("/api/settings", { method: "PUT", body: JSON.stringify(changes) });
  Object.assign(state.me, changes);
}

// The default prompt saves itself a moment after typing stops, and when the dialog closes.
let promptTimer;
async function savePrompt() {
  clearTimeout(promptTimer);
  const text = els.defaultPrompt.value.trim();
  if (text === (state.me.default_prompt || "")) return;
  await saveSettings({ default_prompt: text });
  els.promptSaved.hidden = false;
}
els.defaultPrompt.oninput = () => {
  els.promptSaved.hidden = true;
  clearTimeout(promptTimer);
  promptTimer = setTimeout(savePrompt, 800);
};
els.settings.addEventListener("close", savePrompt);

// Theme: "system" follows the device; the choice is kept in this browser.
const theme = () => localStorage.getItem("theme") || "system";
document.querySelectorAll('input[name="theme"]').forEach((radio) => {
  radio.onchange = () => {
    localStorage.setItem("theme", radio.value);
    document.documentElement.dataset.theme = radio.value;
  };
});

els.notify.onclick = async () => {
  await Notification.requestPermission();
  els.notify.hidden = true;
};

document.querySelectorAll('input[name="access"]').forEach((radio) => {
  radio.onchange = async () => {
    await saveSettings({ full_access: radio.value === "full" });
  };
});

document.querySelectorAll('input[name="reasoning"]').forEach((radio) => {
  radio.onchange = async () => {
    await saveSettings({ reasoning: radio.value === "complex" });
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
