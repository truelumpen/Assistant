// Every call to the server goes through here, so "logged out" is handled once.

export async function api(path, options = {}) {
  // JSON bodies get a JSON header; FormData (file uploads) sets its own.
  const headers = typeof options.body === "string" ? { "Content-Type": "application/json" } : {};
  const resp = await fetch(path, { headers, ...options });
  if (resp.status === 401) {
    location.href = "/login";
    throw new Error("Not logged in");
  }
  return resp;
}

// The error text the server sent, or a fallback.
export async function errorMessage(resp, fallback = "Something went wrong.") {
  try {
    const { detail } = await resp.json();
    return typeof detail === "string" ? detail : fallback;
  } catch {
    return fallback;
  }
}
