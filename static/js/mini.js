// The mini window: the chat alone in a small window, to keep beside the apps
// the assistant is using on your computer. Opened with "?mini".

import { api } from "./api.js";
import { closeSidebar } from "./chats.js";
import { els, state } from "./state.js";

const isMini = new URLSearchParams(location.search).has("mini");

export function startMini() {
  if (!isMini) return;
  document.body.classList.add("mini");
  // A fixed title, so a window manager rule can find it, e.g. in sway:
  // for_window [title="^Assistant mini$"] floating enable, sticky enable
  document.title = "Assistant mini";
  new MutationObserver(() => {
    if (document.title !== "Assistant mini") document.title = "Assistant mini";
  }).observe(document.querySelector("title"), { childList: true });
}

els.popOut.onclick = () => {
  closeSidebar();
  const chat = state.currentId ? `&chat=${state.currentId}` : "";
  window.open(`/?mini${chat}`, "assistant-mini", "popup,width=420,height=760");
};

// Shown while "My computer" is on: that's when a window beside your apps helps.
async function refresh() {
  const { plugins } = await (await api("/api/plugins")).json();
  const device = plugins.find((p) => p.id === "device");
  els.popOut.hidden = isMini || !(device?.enabled && device.status === "ready");
}
refresh();
document.addEventListener("plugins-changed", refresh);
