const API = import.meta.env.VITE_API_URL || "";

const ACCESS_KEY = "luna.access_token";
const REFRESH_KEY = "luna.refresh_token";

// Tokens live in localStorage. That is XSS-readable, which is the accepted
// trade-off for a token-based SPA; the mitigations are short access-token TTLs
// (30 minutes), server-side revocation via token_version, and a strict CSP.
// Moving to httpOnly cookies would require a same-site deployment and CSRF
// protection — see the security notes in README.md.
export const tokens = {
  get access() {
    return localStorage.getItem(ACCESS_KEY) || "";
  },
  get refresh() {
    return localStorage.getItem(REFRESH_KEY) || "";
  },
  set({ access_token, refresh_token }) {
    if (access_token) localStorage.setItem(ACCESS_KEY, access_token);
    if (refresh_token) localStorage.setItem(REFRESH_KEY, refresh_token);
  },
  clear() {
    localStorage.removeItem(ACCESS_KEY);
    localStorage.removeItem(REFRESH_KEY);
  },
};

const listeners = new Set();

/** Notify the app that the session ended so it can show the login screen. */
export function onUnauthorized(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function sessionEnded() {
  tokens.clear();
  listeners.forEach((fn) => fn());
}

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function errorFrom(res) {
  const text = await res.text();
  try {
    const body = JSON.parse(text);
    const detail = body.detail ?? body.message;
    const message = Array.isArray(detail)
      ? detail.map((x) => x.msg || JSON.stringify(x)).join("; ")
      : detail;
    return new ApiError(message || text || res.statusText, res.status);
  } catch {
    return new ApiError(text || res.statusText, res.status);
  }
}

function authHeaders(extra = {}) {
  const access = tokens.access;
  return access ? { ...extra, Authorization: `Bearer ${access}` } : extra;
}

// A single in-flight refresh shared by every concurrent 401, so a burst of
// parallel requests does not fire N refreshes and invalidate each other.
let refreshInFlight = null;

async function refreshAccessToken() {
  if (!tokens.refresh) return false;
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      try {
        const res = await fetch(`${API}/api/auth/refresh`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: tokens.refresh }),
        });
        if (!res.ok) return false;
        tokens.set(await res.json());
        return true;
      } catch {
        return false;
      } finally {
        refreshInFlight = null;
      }
    })();
  }
  return refreshInFlight;
}

/** fetch + bearer token + one transparent refresh-and-retry on 401. */
export async function request(path, opts = {}, { retry = true } = {}) {
  const res = await fetch(`${API}${path}`, { ...opts, headers: authHeaders(opts.headers) });

  if (res.status === 401 && retry && tokens.refresh) {
    if (await refreshAccessToken()) {
      return request(path, opts, { retry: false });
    }
    sessionEnded();
    throw new ApiError("Your session expired. Please sign in again.", 401);
  }
  if (res.status === 401) {
    sessionEnded();
    throw new ApiError("Please sign in.", 401);
  }
  if (!res.ok) throw await errorFrom(res);
  if (res.status === 204) return null;
  return res.json();
}

const json = (path, opts) => request(path, opts);

const jsonBody = (method, body) => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

// ── auth ────────────────────────────────────────────────────────────────────

export async function register(email, password, displayName) {
  const res = await fetch(
    `${API}/api/auth/register`,
    jsonBody("POST", { email, password, display_name: displayName || "" })
  );
  if (!res.ok) throw await errorFrom(res);
  const data = await res.json();
  tokens.set(data);
  return data;
}

export async function login(email, password) {
  const res = await fetch(`${API}/api/auth/login`, jsonBody("POST", { email, password }));
  if (!res.ok) throw await errorFrom(res);
  const data = await res.json();
  tokens.set(data);
  return data;
}

export function logout() {
  tokens.clear();
}

export const me = () => json("/api/auth/me");
export const logoutEverywhere = () => json("/api/auth/logout-all", { method: "POST" });
export const changePassword = (currentPassword, newPassword) =>
  json("/api/auth/change-password", jsonBody("POST", {
    current_password: currentPassword,
    new_password: newPassword,
  }));

// ── config ──────────────────────────────────────────────────────────────────

export async function serverConfig() {
  const res = await fetch(`${API}/api/config`);
  if (!res.ok) throw await errorFrom(res);
  return res.json();
}

// ── chats ───────────────────────────────────────────────────────────────────

export const listChats = () => json("/api/chats");
export const createChat = () => json("/api/chats", { method: "POST" });
export const deleteChat = (id) => json(`/api/chats/${id}`, { method: "DELETE" });
export const renameChat = (id, title) => json(`/api/chats/${id}`, jsonBody("PATCH", { title }));
export const listMessages = (id) => json(`/api/chats/${id}/messages`);
export const usage = () => json("/api/traces/usage");

// ── documents ───────────────────────────────────────────────────────────────

export const listDocuments = (conversationId) =>
  json(`/api/documents${conversationId ? `?conversation_id=${encodeURIComponent(conversationId)}` : ""}`);

export const getDocument = (id) => json(`/api/documents/${id}`);

export async function uploadFile(file, conversationId) {
  const body = new FormData();
  body.append("file", file);
  if (conversationId) body.append("conversation_id", conversationId);
  return request("/api/documents", { method: "POST", body });
}

/**
 * Wait for a document to finish indexing.
 *
 * Uploads return 202 immediately because embedding a large PDF far outlasts a
 * sane request timeout. Asking a question before indexing completes would
 * retrieve nothing from the file the user just attached, so the UI waits.
 */
export async function waitForDocument(id, { timeoutMs = 120000, intervalMs = 800, onTick } = {}) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const doc = await getDocument(id);
    if (doc.status === "ready") return doc;
    if (doc.status === "failed") {
      throw new ApiError(doc.error || `Could not index ${doc.filename}`, 422);
    }
    if (Date.now() > deadline) {
      throw new ApiError(`Indexing ${doc.filename} is taking too long`, 504);
    }
    onTick?.(doc);
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
}

// ── chat stream ─────────────────────────────────────────────────────────────

export async function streamChat({
  conversationId,
  message,
  webSearch,
  documentIds,
  onEvent,
  signal,
}) {
  const res = await fetch(`${API}/api/chat/stream`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({
      conversation_id: conversationId,
      message,
      web_search: webSearch,
      document_ids: documentIds || [],
    }),
    signal,
  });

  if (res.status === 401) {
    if (await refreshAccessToken()) {
      return streamChat({ conversationId, message, webSearch, documentIds, onEvent, signal });
    }
    sessionEnded();
    throw new ApiError("Your session expired. Please sign in again.", 401);
  }
  if (!res.ok) throw await errorFrom(res);
  if (!res.body) throw new ApiError("Streaming is not supported by this browser", 500);

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  // Returns true when the terminal [DONE] frame is seen.
  const consume = (chunk) => {
    for (const frame of chunk.split("\n\n")) {
      // ": keepalive" comment frames have no data line and are skipped here.
      const line = frame.split("\n").find((l) => l.startsWith("data: "));
      if (!line) continue;
      const payload = line.slice(6);
      if (payload === "[DONE]") return true;
      try {
        onEvent(JSON.parse(payload));
      } catch {
        /* a partial frame; the next read completes it */
      }
    }
    return false;
  };

  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) {
        consume(buffer + decoder.decode());
        return;
      }
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split("\n\n");
      buffer = frames.pop() || "";
      if (consume(frames.join("\n\n"))) return;
    }
  } finally {
    // Without this an aborted stream leaves the connection open and the server
    // keeps generating tokens nobody will read.
    reader.cancel().catch(() => {});
  }
}
