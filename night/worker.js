// The Cloudflare Worker in front of the home-server sites. See serve.js.
import gamePage from "./game.html";
import { serve } from "./serve.js";

export default {
  fetch: (request) => serve(request, fetch, gamePage),
};
