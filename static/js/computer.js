// The cloud computer view: its live screen beside the chat, and taking over.

import { api, errorMessage } from "./api.js";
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
// The server decides who has the browser. While the user has it, the assistant's
// browser tools are refused; "Hand back" (or closing this view) returns it.

const taking = () => els.screen.classList.contains("interactive");

function showTakeOver(on) {
  els.takeOver.setAttribute("aria-pressed", on);
  els.takeOver.textContent = on ? "Hand back" : "Take over";
  els.screen.classList.toggle("interactive", on);
  if (on) els.screen.focus();
}

async function setTakeOver(on) {
  if (on === taking()) return;
  els.takeOver.disabled = true;
  try {
    const resp = await api("/api/computer/takeover", { method: "POST", body: JSON.stringify({ on }) });
    if (!resp.ok) throw new Error(await errorMessage(resp, "The computer isn't available right now."));
    showTakeOver(on);
  } catch (err) {
    // Not taken over (or not handed back): the button keeps saying what is true.
    toast(on ? `Couldn't take over. ${err.message}` : `Couldn't hand back. ${err.message}`);
  } finally {
    els.takeOver.disabled = false;
  }
}

// A click or key of the user's. The server refuses it once the take-over has lapsed
// (five minutes without input): show that, instead of a button that still says "Hand back".
async function send(input) {
  try {
    const resp = await api("/api/computer/input", { method: "POST", body: JSON.stringify(input) });
    if (resp.status === 409) {
      showTakeOver(false);
      toast("Your take-over ended. Press Take over to continue.");
    }
  } catch {
    // A lost click during a network blip: the live view shows that nothing happened.
  }
}

// Closing the tab mid-take-over hands the browser back at once, not after the timeout.
addEventListener("pagehide", () => {
  if (!taking()) return;
  const body = new Blob([JSON.stringify({ on: false })], { type: "application/json" });
  navigator.sendBeacon("/api/computer/takeover", body);
});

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
  try {
    const resp = await api("/api/computer", { method: "DELETE" });
    toast(resp.ok ? "The computer was reset" : "The computer couldn't be reset. Nothing was deleted.");
    if (resp.ok) showTakeOver(false);
  } catch {
    toast("The computer couldn't be reset. Nothing was deleted.");
  } finally {
    connect();
  }
};

// The agent started browsing: show its screen.
hooks.onComputer = () => {
  if (els.computer.hidden) openComputer();
};

