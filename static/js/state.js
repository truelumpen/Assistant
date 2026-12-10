// Page elements and the little bit of state the modules share.

const $ = (id) => document.getElementById(id);

export const els = {
  sidebar: $("sidebar"), scrim: $("scrim"), menu: $("menu"),
  chatList: $("chat-list"), newChat: $("new-chat"),
  avatar: $("avatar"), accountName: $("account-name"), logout: $("logout"),
  settings: $("settings"), collapse: $("collapse"), search: $("search"), searchBox: $("search-box"), popOut: $("pop-out"), openSettings: $("open-settings"), closeSettings: $("close-settings"),
  memoryList: $("memory-list"), deleteAccount: $("delete-account"),
  defaultPrompt: $("default-prompt"), promptSaved: $("prompt-saved"), taskList: $("task-list"), notify: $("notify"),
  pair: $("pair"), pairCommand: $("pair-command"), copyPair: $("copy-pair"), closePair: $("close-pair"),
  title: $("chat-title"), messages: $("messages"), empty: $("empty"),
  composer: $("composer"), input: $("input"), send: $("send"), reasoning: $("reasoning"), reasoningLabel: $("reasoning-label"),
  pending: $("pending"), attach: $("attach"), fileInput: $("file-input"), mic: $("mic"),
  inputRow: $("input-row"), recorder: $("recorder"), bars: $("bars"),
  recordTime: $("record-time"), recordCancel: $("record-cancel"), recordDone: $("record-done"),
  
  pluginGrid: $("plugin-grid"), connectorList: $("connector-list"),
  connectorForm: $("connector-form"), connectorError: $("connector-error"), toast: $("toast"),
  computer: $("computer"), closeComputer: $("close-computer"),
  computerUrl: $("computer-url"), takeOver: $("take-over"), resetComputer: $("reset-computer"),
  screen: $("screen"), screenImage: $("screen-image"), screenHint: $("screen-hint"),
};

export const state = {
  chats: [],          // [{id, title}], newest first
  currentId: null,    // null = a new chat that is not saved until the first message
  replying: false,    // true while a reply streams in
  me: null,           // the logged-in user, from /api/me
  pending: [],        // files picked for the next message: {id, name, kind, uploading}
};
