// The mini window: the chat alone in a small window, to keep beside the apps
// the assistant is using on your computer. Opened with "?mini".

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
