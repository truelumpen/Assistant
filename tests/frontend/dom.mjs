// A stand-in for the browser, just big enough to load the page's scripts in Node
// and watch what they do: elements remember what was set on them, fetch answers
// from a script the test writes. No framework: the scripts under test are plain
// modules, so a few dozen lines of fake DOM are all they need.

export function element(extra = {}) {
  const classes = new Set();
  const node = {
    hidden: false, disabled: false, checked: false, value: "", textContent: "", className: "",
    children: [], dataset: {}, style: {}, attributes: {}, listeners: {},
    classList: {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c),
      toggle: (c, on = !classes.has(c)) => (on ? classes.add(c) : classes.delete(c)),
    },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    getAttribute(name) { return this.attributes[name]; },
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = nodes; },
    remove() { this.removed = true; },
    querySelector: () => element(),
    querySelectorAll: () => [],
    addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); },
    fire(type, event = {}) { return Promise.all((this.listeners[type] || []).map((fn) => fn({ preventDefault() {}, ...event }))); },
    focus() {}, reset() {}, showModal() {}, close() {}, click() { return this.onclick?.(); },
    requestSubmit() {}, getBoundingClientRect: () => ({ left: 0, top: 0, width: 1, height: 1 }),
    ...extra,
  };
  return node;
}

const byId = new Map();
const radios = {
  access: [element({ value: "ask" }), element({ value: "full" })],
  theme: [element({ value: "system" }), element({ value: "light" }), element({ value: "dark" })],
};
const connectorButton = element({ textContent: "Add" });

export const dom = {
  byId: (id) => byId.get(id) ?? byId.set(id, element({ id })).get(id),
  radios,
  connectorButton,
  alerts: [],
  requests: [],   // every fetch: {path, method}
  answers: [],    // what fetch answers, in order: a Response, or an Error to throw (a lost connection)
};

// The server said yes / said no with an explanation.
export const ok = (body = {}) => new Response(JSON.stringify(body), { status: 200 });
export const refused = (status, detail) =>
  new Response(JSON.stringify(detail === undefined ? {} : { detail }), { status });

globalThis.document = {
  getElementById: dom.byId,
  createElement: () => element(),
  createTextNode: (text) => ({ textContent: text }),
  querySelector(selector) {
    const radio = /input\[name="(\w+)"\]\[value="(\w+)"\]/.exec(selector);
    if (radio) return radios[radio[1]].find((r) => r.value === radio[2]);
    return dom.byId(`selector:${selector}`);
  },
  querySelectorAll(selector) {
    const group = /input\[name="(\w+)"\]$/.exec(selector);
    return group ? radios[group[1]] : [];
  },
  addEventListener() {}, dispatchEvent() {},
  body: element(), documentElement: element(), hidden: false,
};
dom.byId("connector-form").querySelector = () => connectorButton;
dom.byId("settings").querySelectorAll = () => [];
globalThis.window = globalThis;
globalThis.location = { href: "/", search: "" };
globalThis.localStorage = { getItem: () => null, setItem() {} };
globalThis.matchMedia = () => ({ matches: false });
globalThis.alert = (text) => dom.alerts.push(text);
globalThis.confirm = () => true;
globalThis.addEventListener = () => {};
globalThis.Event = globalThis.Event ?? class {};
// new FormData(form) wants a real <form>; the fake one has no fields to read.
const RealFormData = globalThis.FormData;
globalThis.FormData = class extends RealFormData {
  constructor() { super(); }
};
globalThis.DOMPurify = { addHook() {}, sanitize: (html) => html };
globalThis.marked = { parse: (text) => text };
globalThis.fetch = async (path, options = {}) => {
  dom.requests.push({ path, method: options.method || "GET" });
  const answer = dom.answers.shift() ?? ok();
  if (answer instanceof Error) throw answer;
  return answer;
};

// Lets the page's un-awaited async work (a click handler, a submit) run to its end.
export const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
