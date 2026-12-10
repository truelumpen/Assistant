// Every call to the server goes through here, so "logged out" and "that didn't
// work" are each handled once.
//
// The rule: api() gives back a response only if the server said yes. Anything else
// throws an ApiError carrying the server's own explanation, so a caller that goes
// on after `await api(...)` knows the thing really happened, and code that changes
// what the page shows can sit right after it. (fetch alone doesn't work that way:
// it resolves normally on a 503, and "saved" would be shown for a save that failed.)

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

export async function api(path, options = {}) {
  // JSON bodies get a JSON header; FormData (file uploads) sets its own.
  const headers = typeof options.body === "string" ? { "Content-Type": "application/json" } : {};
  const resp = await fetch(path, { headers, ...options });
  if (resp.status === 401) {
    location.href = "/login";
    throw new ApiError("Not logged in", 401);
  }
  if (!resp.ok) throw new ApiError(await detail(resp), resp.status);
  return resp;
}

// The error text the server sent ({"detail": "..."}), if it sent one.
async function detail(resp) {
  try {
    const body = await resp.json();
    return typeof body.detail === "string" ? body.detail : "";
  } catch {
    return "";
  }
}

// What to tell the user about a failed call: the server's words if it gave any,
// otherwise the fallback (also for a lost connection, where fetch itself throws).
export function problem(err, fallback = "Something went wrong. Please try again.") {
  return (err instanceof ApiError && err.message) || fallback;
}
