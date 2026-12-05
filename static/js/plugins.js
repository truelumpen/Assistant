// The Plugins panel: a card with a switch per plugin, and custom connectors.

import { api, errorMessage } from "./api.js";
import { closeSidebar } from "./chats.js";
import { els } from "./state.js";

// Simple line icons (inner SVG paths, 24x24 grid), so cards look the same on every device.
const ICONS = {
  web: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  memory: '<path d="M12 3a6 6 0 0 0-4 10.5V17h8v-3.5A6 6 0 0 0 12 3z"/><path d="M9 21h6"/>',
  google_calendar: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>',
  gmail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
  google_drive: '<path d="M8 3h8l6 11-4 7H6l-4-7z"/><path d="M8 3l6 11h8M2 14h12l-4 7"/>',
  maps: '<path d="M12 21s-7-6.2-7-11a7 7 0 0 1 14 0c0 4.8-7 11-7 11z"/><circle cx="12" cy="10" r="2.5"/>',
  github: '<circle cx="6" cy="6" r="2"/><circle cx="6" cy="18" r="2"/><circle cx="18" cy="8" r="2"/><path d="M6 8v8M18 10c0 4-6 3-10.5 6.5"/>',
  notion: '<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 13h7M9 17h5"/>',
  telegram: '<path d="M21 4 3 11l6 2 2 6 3-4 5 4z"/><path d="m9 13 8-6"/>',
  computer: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M7 8h4M7 11h7"/><path d="M8 20h8M12 16v4"/>',
  device: '<rect x="2" y="4" width="20" height="13" rx="2"/><path d="M8 8l3 2.5L8 13M13 13h3"/><path d="M6 20h12"/>',
  default: '<path d="M9 2v6M15 2v6M6 8h12v4a6 6 0 0 1-12 0zM12 18v4"/>',
};

function icon(id) {
  const svg = `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICONS[id] ?? ICONS.default}</svg>`;
  const el = document.createElement("span");
  el.className = "plugin-icon";
  el.innerHTML = svg; // our own constant markup, never user text
  return el;
}

const STATUS_NOTES = {
  unavailable: "Not set up on this server yet",
  needs_connect: "Connect your account to switch on",
};

export function toast(text) {
  els.toast.textContent = text;
  els.toast.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (els.toast.hidden = true), 4000);
}

async function load() {
  const { plugins, connectors } = await (await api("/api/plugins")).json();
  els.pluginGrid.replaceChildren(...plugins.map(card));
  els.connectorList.replaceChildren(...connectors.map(connectorRow));
  return plugins;
}

function card(plugin) {
  const el = document.createElement("div");
  el.className = "plugin-card";
  el.dataset.status = plugin.status;


  const text = document.createElement("div");
  text.className = "plugin-text";
  const name = document.createElement("strong");
  name.textContent = plugin.name;
  const description = document.createElement("span");
  description.className = "muted small";
  description.textContent = plugin.description;
  text.append(name, description);
  if (plugin.detail) {
    const detail = document.createElement("span");
    detail.className = "plugin-note small";
    detail.textContent = plugin.detail;
    text.append(detail);
  }
  if (STATUS_NOTES[plugin.status]) {
    const note = document.createElement("span");
    note.className = "plugin-note small";
    note.textContent = STATUS_NOTES[plugin.status];
    text.append(note);
  }
  if (plugin.needs_account && plugin.status === "ready") {
    const disconnect = document.createElement("button");
    disconnect.className = "link-btn small";
    disconnect.textContent = "Disconnect";
    disconnect.onclick = async () => {
      if (!confirm(`Disconnect ${plugin.name}? Assistant will forget its access.`)) return;
      await api(`/api/plugins/${plugin.id}/connection`, { method: "DELETE" });
      load();
    };
    text.append(disconnect);
  }

  el.append(icon(plugin.id), text, toggle(plugin));
  return el;
}

// A plain on/off switch; `onChange` gets the new value and the input itself.
function makeSwitch({ checked, disabled = false, label, onChange }) {
  const wrapper = document.createElement("label");
  wrapper.className = "switch";
  const input = document.createElement("input");
  input.type = "checkbox";
  input.checked = checked;
  input.disabled = disabled;
  input.setAttribute("aria-label", label);
  input.onchange = () => onChange(input.checked, input);
  wrapper.append(input, document.createElement("span"));
  return wrapper;
}

function toggle(plugin) {
  return makeSwitch({
    checked: plugin.enabled && plugin.status === "ready",
    disabled: plugin.status === "unavailable",
    label: `${plugin.name} on or off`,
    onChange: async (enabled, input) => {
      const resp = await api(`/api/plugins/${plugin.id}`, {
        method: "PUT",
        body: JSON.stringify({ enabled }),
      });
      const result = await resp.json();
      document.dispatchEvent(new Event("plugins-changed"));
      if (result.connect_url || result.pair_command) {
        input.checked = false; // it turns on once the account is linked
        if (result.pair_command) showPairing(plugin, result.pair_command);
        else startConnect(plugin, result.connect_url);
      }
    },
  });
}

function startConnect(plugin, url) {
  if (url.startsWith("/")) {
    location.href = url; // OAuth: off to the provider's consent page and back
    return;
  }
  // Telegram: the link opens the bot; we wait for the user to press Start there.
  window.open(url, "_blank", "noopener");
  toast("Press Start in Telegram to finish connecting…");
  waitUntilReady(plugin, 120_000);
}

// Checks every few seconds whether the plugin got connected elsewhere
// (in Telegram, or a terminal), up to `ms`. Calls `onReady` when it did.
function waitUntilReady(plugin, ms, onReady = () => {}) {
  const deadline = Date.now() + ms;
  const timer = setInterval(async () => {
    const plugins = await load();
    const now = plugins.find((p) => p.id === plugin.id);
    if (now?.status === "ready") {
      clearInterval(timer);
      toast(`${plugin.name} connected ✓`);
      onReady();
    } else if (Date.now() > deadline) {
      clearInterval(timer);
    }
  }, 3000);
  return timer;
}

// My computer: show the command to run there, and close once the bridge pairs.
function showPairing(plugin, command) {
  els.pairCommand.textContent = command;
  els.pair.showModal();
  const timer = waitUntilReady(plugin, 600_000, () => els.pair.close());
  els.pair.addEventListener("close", () => clearInterval(timer), { once: true });
}

els.copyPair.onclick = async () => {
  await navigator.clipboard.writeText(els.pairCommand.textContent);
  els.copyPair.textContent = "Copied";
  setTimeout(() => (els.copyPair.textContent = "Copy"), 1500);
};
els.closePair.onclick = () => els.pair.close();

// ---------- Custom connectors ----------

function connectorRow(connector) {
  const li = document.createElement("li");
  const text = document.createElement("div");
  const name = document.createElement("strong");
  name.textContent = connector.name;
  const tools = document.createElement("span");
  tools.className = "muted small";
  tools.textContent = `${connector.tools.length} tools · ${new URL(connector.url).host}`;
  text.append(name, tools);

  const remove = document.createElement("button");
  remove.className = "link-btn small";
  remove.textContent = "Remove";
  remove.onclick = async () => {
    await api(`/api/connectors/${connector.id}`, { method: "DELETE" });
    load();
  };

  const sw = makeSwitch({
    checked: connector.enabled,
    label: `${connector.name} on or off`,
    onChange: (enabled) =>
      api(`/api/connectors/${connector.id}`, { method: "PUT", body: JSON.stringify({ enabled }) }),
  });

  li.append(text, remove, sw);
  return li;
}

els.connectorForm.onsubmit = async (e) => {
  e.preventDefault();
  const form = new FormData(els.connectorForm);
  const button = els.connectorForm.querySelector("button");
  button.disabled = true;
  button.textContent = "Connecting…";
  els.connectorError.hidden = true;
  const resp = await api("/api/connectors", {
    method: "POST",
    body: JSON.stringify(Object.fromEntries(form)),
  });
  button.disabled = false;
  button.textContent = "Add";
  if (!resp.ok) {
    els.connectorError.textContent = await errorMessage(resp, "Couldn't add that connector.");
    els.connectorError.hidden = false;
    return;
  }
  const added = await resp.json();
  els.connectorForm.reset();
  toast(`${added.name} added with ${added.tools.length} tools`);
  load();
};

// ---------- Opening ----------

export async function openPlugins() {
  closeSidebar();
  els.plugins.showModal();
  await load();
}

// After an OAuth round trip the provider sends the user back to /?plugin_connected=…
export function handleReturnFromConnect() {
  const params = new URLSearchParams(location.search);
  if (params.has("plugin_connected")) toast("Connected ✓ The plugin is on.");
  if (params.has("plugin_error")) toast("Connecting didn't finish. Please try again.");
  if (params.has("plugin_connected") || params.has("plugin_error")) {
    history.replaceState(null, "", "/"); // tidy the address bar
    openPlugins();
  }
}

els.openPlugins.onclick = openPlugins;
els.closePlugins.onclick = () => els.plugins.close();
els.plugins.onclick = (e) => { if (e.target === els.plugins) els.plugins.close(); };
