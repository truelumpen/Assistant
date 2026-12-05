// Decides, for each request, between the real site and the night page.
// Kept free of Cloudflare specifics so it can be tested with plain Node.

// Cloudflare's own status codes for "the origin didn't answer": the tunnel is
// down (530) or the app behind it is (502, 52x). 503 is left alone on purpose:
// the app itself uses it for "too busy right now".
const ORIGIN_DOWN = new Set([502, 504, 520, 521, 522, 523, 524, 530]);

const SITES = {
  "assistant.truelumpen.dev": "Assistant",
  "buysen.truelumpen.dev": "Buysen",
};

export async function serve(request, fetchOrigin, gamePage) {
  let response = null;
  try {
    response = await fetchOrigin(request);
  } catch {
    // no answer at all: treat like a down origin
  }
  if (response && !ORIGIN_DOWN.has(response.status)) return response;

  // Only someone opening a page gets the game. API calls and assets get a plain
  // 503, so scripts see a clear error instead of an HTML page they can't parse.
  const wantsPage = request.method === "GET" && (request.headers.get("accept") || "").includes("text/html");
  const headers = { "cache-control": "no-store", "retry-after": "300" };
  if (!wantsPage) {
    return new Response("The server is asleep. Back at 9:00 AM Chicago time.", { status: 503, headers });
  }
  const site = SITES[new URL(request.url).hostname] ?? "This site";
  return new Response(gamePage.replaceAll("{{SITE}}", site), {
    status: 503,
    headers: { ...headers, "content-type": "text/html; charset=utf-8" },
  });
}
