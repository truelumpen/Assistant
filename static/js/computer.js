// The cloud computer view: its live screen beside the chat, and taking over.

import { api } from "./api.js";
import { closeSidebar } from "./chats.js";
import { hooks } from "./composer.js";
import { toast } from "./plugins.js";
import { els } from "./state.js";

let stream = null; // the EventSource bringing screen frames, while the panel is open

export function openComputer() {
  closeSidebar();
  document.body.classList.add("computer-open");
  els.computer.hidden = false;
  connect();
}

function closeComputer() {
  disconnect();
  setTakeOver(false);
  els.computer.hidden = true;
  document.body.classList.remove("computer-open");
}

function connect() {
  if (stream) return;
  // Each message is one new frame: {url, frame (base64 JPEG)}.
  stream = new EventSource("/api/computer/view");
  stream.onmessage = (e) => {
    const { url, frame } = JSON.parse(e.data);
    els.screenImage.src = `data:image/jpeg;base64,${frame}`;
    els.screenImage.hidden = false;
    els.screenHint.hidden = true;
    els.computerUrl.textContent = url === "about:blank" ? "" : url;
  };
  // EventSource retries a dropped connection by itself, but gives up for good on an
  // error answer, e.g. while the computer is still starting on the first browsing
  // step. Try again until it's up, for as long as the panel is open.
  stream.onerror = () => {
    if (stream?.readyState !== EventSource.CLOSED) return;
    stream = null;
    setTimeout(() => {
      if (!els.computer.hidden && !document.hidden) connect();
    }, 2000);
  };
}

function disconnect() {
  stream?.close();
  stream = null;
}

// No one is watching a hidden tab: stop the stream so the computer can go idle.
document.addEventListener("visibilitychange", () => {
  if (els.computer.hidden) return;
  if (document.hidden) disconnect();
  else connect();
});

// ---------- Taking over ----------

function setTakeOver(on) {
  els.takeOver.setAttribute("aria-pressed", on);
  els.takeOver.textContent = on ? "Hand back" : "Take over";
  els.screen.classList.toggle("interactive", on);
  if (on) els.screen.focus();
}

const taking = () => els.screen.classList.contains("interactive");

function send(input) {
  return api("/api/computer/input", { method: "POST", body: JSON.stringify(input) });
}

// Where on the page a mouse event landed, as fractions (0..1) of the image's size.
function position(e) {
  const box = els.screenImage.getBoundingClientRect();
  return { x: (e.clientX - box.left) / box.width, y: (e.clientY - box.top) / box.height };
}

els.screenImage.addEventListener("click", (e) => {
  if (taking()) send({ kind: "click", ...position(e) });
});

els.screen.addEventListener("wheel", (e) => {
  if (!taking()) return;
  e.preventDefault();
  send({ kind: "scroll", dy: e.deltaY, ...position(e) });
}, { passive: false });

const SPECIAL_KEYS = new Set([
  "Enter", "Backspace", "Tab", "Escape", "Delete",
  "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown",
]);

els.screen.addEventListener("keydown", (e) => {
  if (!taking() || e.metaKey || e.ctrlKey) return;
  if (SPECIAL_KEYS.has(e.key)) send({ kind: "key", key: e.key });
  else if (e.key.length === 1) send({ kind: "text", text: e.key });
  else return;
  e.preventDefault();
});

els.takeOver.onclick = () => setTakeOver(!taking());
els.closeComputer.onclick = closeComputer;

els.resetComputer.onclick = async () => {
  if (!confirm("Reset the computer? Its saved logins, cookies and files will be deleted.")) return;
  disconnect();
  els.screenImage.hidden = true;
  els.screenHint.hidden = false;
  await api("/api/computer", { method: "DELETE" });
  toast("The computer was reset");
  connect();
};

// The agent started browsing: show its screen.
hooks.onComputer = () => {
  if (els.computer.hidden) openComputer();
};

