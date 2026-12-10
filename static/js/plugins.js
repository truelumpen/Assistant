// The Plugins panel: a card with a switch per plugin, and custom connectors.

import { api, problem } from "./api.js";
import { els } from "./state.js";

// Line icons (inner SVG paths, 24x24 grid) for Assistant's own plugins.
const ICONS = {
  tasks: '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2.5 2.5M5 3 2 6M19 3l3 3"/>',
  memory: '<path d="M12 3a6 6 0 0 0-4 10.5V17h8v-3.5A6 6 0 0 0 12 3z"/><path d="M9 21h6"/>',
  device: '<rect x="2" y="4" width="20" height="13" rx="2"/><path d="M8 8l3 2.5L8 13M13 13h3"/><path d="M6 20h12"/>',
  default: '<path d="M9 2v6M15 2v6M6 8h12v4a6 6 0 0 1-12 0zM12 18v4"/>',
};

// Official logos for the brands, served from /static/icons.
const LOGOS = {
  maps: "maps.png",
  github: "github.svg",
  notion: "notion.svg",
  telegram: "telegram.svg",
};

function icon(id) {
  if (LOGOS[id]) {
    const el = document.createElement("span");
    el.className = "plugin-icon brand";  // not "logo": that class is the app's own logo, drawn as a mask
    const img = document.createElement("img");
    img.src = `/static/icons/${LOGOS[id]}`;
    img.alt = "";
    el.append(img);
    return el;
  }
  const svg = `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICONS[id] ?? ICONS.default}</svg>`;
  const el = document.createElement("span");
  el.className = "plugin-icon";
  // fixmyslop-ignore[sec/raw-html] our own constant markup, never user text
  el.innerHTML = svg;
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

// Draws the cards from what the server has. Called after every change, working
// or not: a switch then shows the plugin's real state, never the click.
async function load() {
  try {
    const { plugins, connectors } = await (await api("/api/plugins")).json();
    els.pluginGrid.replaceChildren(...plugins.map(card));
    els.connectorList.replaceChildren(...connectors.map(connectorRow));
    return plugins;
  } catch (err) {
    toast(problem(err, "Couldn't load your plugins."));
    return [];
  }
}

// One change on the server, then the cards again. Says so if it didn't work.
async function change(path, options, failed) {
  try {
    return await (await api(path, options)).json();
  } catch (err) {
    toast(problem(err, failed));
    return null;
  } finally {
    await load();
  }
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
      await change(`/api/plugins/${plugin.id}/connection`, { method: "DELETE" },
        `${plugin.name} is still connected: disconnecting didn't work.`);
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
    onChange: async (enabled) => {
      const result = await change(`/api/plugins/${plugin.id}`,
        { method: "PUT", body: JSON.stringify({ enabled }) }, `${plugin.name} wasn't switched ${enabled ? "on" : "off"}.`);
      if (!result) return;
      document.dispatchEvent(new Event("plugins-changed"));
      // An unconnected plugin turns on once its account is linked.
      if (result.pair_command) showPairing(plugin, result.pair_command);
      else if (result.connect_url) startConnect(plugin, result.connect_url);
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
  remove.onclick = () => change(`/api/connectors/${connector.id}`, { method: "DELETE" },
    `${connector.name} wasn't removed.`);

  const sw = makeSwitch({
    checked: connector.enabled,
    label: `${connector.name} on or off`,
    onChange: (enabled) => change(`/api/connectors/${connector.id}`,
      { method: "PUT", body: JSON.stringify({ enabled }) }, `${connector.name} wasn't switched ${enabled ? "on" : "off"}.`),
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
  try {
    const resp = await api("/api/connectors", {
      method: "POST",
      body: JSON.stringify(Object.fromEntries(form)),
    });
    const added = await resp.json();
    els.connectorForm.reset();
    toast(`${added.name} added with ${added.tools.length} tools`);
    load();
  } catch (err) {
    els.connectorError.textContent = problem(err, "Couldn't add that connector.");
    els.connectorError.hidden = false;
  } finally {
    button.disabled = false;  // also when the connection dropped: the form must stay usable
    button.textContent = "Add";
  }
};

// ---------- Opening ----------

// Plugins is a tab in Settings; its cards load each time the tab opens.
export function openPlugins() {
  els.openSettings.click();
  document.querySelector('[data-tab="plugins"]').click();
}
document.querySelector('[data-tab="plugins"]').addEventListener("click", load);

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

