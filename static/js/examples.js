// The example prompts on an empty chat: a slowly moving row of cards, one per
// thing the assistant can do. Clicking one sends it.

import { autoGrow, updateSendButton } from "./composer.js";
import { els } from "./state.js";

const EXAMPLES = [
  { tool: "Cloud computer", text: "Go to buysen.truelumpen.dev, log in as demo, buy a phone charger and send me a screenshot" },
  { tool: "Web search", text: "What did OpenAI, Google and Nvidia announce this week?" },
  { tool: "Maps", text: "Show me how to get from SFO to Mountain View by Caltrain" },
  { tool: "Scheduled tasks", text: "Every weekday at 8 am, send me the top 3 AI news stories" },
  { tool: "Cloud computer", text: "Use your terminal to work out the monthly payment on a $1.6M home at 6.5% over 30 years" },
  { tool: "Memory", text: "Remember that I live in Palo Alto and I'm vegetarian" },
  { tool: "Web search", text: "Find a well-reviewed ramen place in San Jose that's open after 9 pm" },
  { tool: "Scheduled tasks", text: "Remind me tomorrow at 9 am to prep for my interview" },
  { tool: "My computer", text: "What's in the Downloads folder on my computer?" },
  { tool: "Maps", text: "Show me a bike route from the Ferry Building to the Golden Gate Bridge" },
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
