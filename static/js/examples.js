// The example prompts on an empty chat: a slowly moving row of cards, one per
// thing the assistant can do. Clicking one sends it.

import { autoGrow, updateSendButton } from "./composer.js";
import { els } from "./state.js";

const EXAMPLES = [
  { tool: "Cloud computer", text: "Go to buysen.truelumpen.dev, log in as demo, buy a phone charger and send me a screenshot" },
  { tool: "Web search", text: "Is it going to snow in Chicago this weekend?" },
  { tool: "Maps", text: "Show me how to walk from Union Station to Navy Pier in Chicago" },
  { tool: "My computer", text: "What's in the Downloads folder on my computer?" },
  { tool: "Memory", text: "Remember that I'm vegetarian" },
  { tool: "Cloud computer", text: "Use your terminal to work out how many days are left until New Year" },
  { tool: "Web search", text: "What are the top tech news stories today?" },
  { tool: "Maps", text: "Where is the nearest coffee shop to the Art Institute of Chicago?" },
];

function card({ tool, text }) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "example";
  const label = document.createElement("span");
  label.className = "example-tool";
  label.textContent = tool;
  const prompt = document.createElement("span");
  prompt.textContent = text;
  button.append(label, prompt);
  button.onclick = () => {
    els.input.value = text;
    autoGrow();
    updateSendButton();
    els.composer.requestSubmit();
  };
  return button;
}

const track = document.createElement("div");
track.className = "examples-track";
// The cards twice in a row: the animation slides by exactly one set, so the loop has no seam.
track.append(...EXAMPLES.map(card), ...EXAMPLES.map(card));
track.querySelectorAll(".example").forEach((el, i) => {
  if (i >= EXAMPLES.length) el.setAttribute("aria-hidden", "true"), (el.tabIndex = -1);
});
const row = document.createElement("div");
row.className = "examples";
row.append(track);
els.empty.querySelector(".empty-inner").append(row);
