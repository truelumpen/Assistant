// The mini window: the chat alone in a small window, to keep beside the apps
// the assistant is using on your computer. Opened with "?mini", from the
// pop-out button that shows while "My computer" is connected.

import { api } from "./api.js";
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
  const chat = state.currentId ? `&chat=${state.currentId}` : "";
  window.open(`/?mini${chat}`, "assistant-mini", "popup,width=420,height=760");
};

async function refreshPopOut() {
  if (isMini) return;
  let plugins;
  try {
    ({ plugins } = await (await api("/api/plugins")).json());
  } catch {
    return;  // the button stays as it was
  }
  const device = plugins.find((p) => p.id === "device");
  els.popOut.hidden = !(device?.enabled && device.status === "ready");
}
refreshPopOut();
document.addEventListener("plugins-changed", refreshPopOut);
els.settings.addEventListener("close", refreshPopOut); // e.g. after pairing in Settings › Plugins
