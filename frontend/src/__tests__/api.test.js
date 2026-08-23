import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  listChats,
  login,
  onUnauthorized,
  request,
  streamChat,
  tokens,
  waitForDocument,
} from "../api.js";

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function sseResponse(frames) {
  const encoder = new TextEncoder();
  const stream = new ReadableStream({
    start(controller) {
      for (const frame of frames) controller.enqueue(encoder.encode(frame));
      controller.close();
    },
  });
  return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("token storage", () => {
  it("persists and clears tokens", () => {
    tokens.set({ access_token: "a", refresh_token: "r" });
    expect(tokens.access).toBe("a");
    expect(tokens.refresh).toBe("r");
    tokens.clear();
    expect(tokens.access).toBe("");
  });
});

describe("request", () => {
  it("attaches the bearer token", async () => {
    tokens.set({ access_token: "abc", refresh_token: "r" });
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse([{ id: "1" }]));
    vi.stubGlobal("fetch", fetchMock);

    await listChats();

    expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe("Bearer abc");
  });

  it("sends no Authorization header when signed out", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse([]));
    vi.stubGlobal("fetch", fetchMock);

    await listChats();

    expect(fetchMock.mock.calls[0][1].headers.Authorization).toBeUndefined();
  });

  it("refreshes once on 401 and retries the original request", async () => {
    tokens.set({ access_token: "stale", refresh_token: "good" });
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ detail: "expired" }, 401))
      .mockResolvedValueOnce(jsonResponse({ access_token: "fresh", refresh_token: "good" }))
      .mockResolvedValueOnce(jsonResponse([{ id: "1" }]));
    vi.stubGlobal("fetch", fetchMock);

    const result = await listChats();

    expect(result).toEqual([{ id: "1" }]);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(tokens.access).toBe("fresh");
    // The retry carries the new token, not the stale one.
    expect(fetchMock.mock.calls[2][1].headers.Authorization).toBe("Bearer fresh");
  });

  it("signs out when the refresh token is also rejected", async () => {
    tokens.set({ access_token: "stale", refresh_token: "bad" });
    const seen = vi.fn();
    const unsubscribe = onUnauthorized(seen);
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(jsonResponse({ detail: "expired" }, 401))
        .mockResolvedValueOnce(jsonResponse({ detail: "revoked" }, 401))
    );

    await expect(listChats()).rejects.toThrow(ApiError);
    expect(seen).toHaveBeenCalled();
    expect(tokens.access).toBe("");
    unsubscribe();
  });

  it("does not loop when the retried request also 401s", async () => {
    tokens.set({ access_token: "stale", refresh_token: "good" });
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ detail: "expired" }, 401))
      .mockResolvedValueOnce(jsonResponse({ access_token: "fresh", refresh_token: "good" }))
      .mockResolvedValueOnce(jsonResponse({ detail: "still bad" }, 401));
    vi.stubGlobal("fetch", fetchMock);

    await expect(listChats()).rejects.toThrow(ApiError);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("surfaces the server's error message", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "chat not found" }, 404)));
    await expect(listChats()).rejects.toThrow("chat not found");
  });

  it("returns null for 204", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 204 })));
    await expect(request("/api/auth/logout-all", { method: "POST" })).resolves.toBeNull();
  });
});

describe("login", () => {
  it("stores tokens on success", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ access_token: "a", refresh_token: "r" }))
    );
    await login("user@example.com", "Str0ng!Passw0rd");
    expect(tokens.access).toBe("a");
  });

  it("throws without storing anything on failure", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ detail: "invalid email or password" }, 401))
    );
    await expect(login("user@example.com", "wrong")).rejects.toThrow("invalid email or password");
    expect(tokens.access).toBe("");
  });
});

describe("streamChat", () => {
  it("parses SSE frames into events", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse([
          'data: {"type":"conversation","id":"c1","title":"Hi"}\n\n',
          'data: {"type":"token","content":"Hel"}\n\n',
          'data: {"type":"token","content":"lo"}\n\n',
          "data: [DONE]\n\n",
        ])
      )
    );

    const events = [];
    await streamChat({ message: "hi", onEvent: (e) => events.push(e) });

    expect(events.map((e) => e.type)).toEqual(["conversation", "token", "token"]);
    expect(events[1].content + events[2].content).toBe("Hello");
  });

  it("ignores keepalive comment frames", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse([": keepalive\n\n", 'data: {"type":"token","content":"x"}\n\n', "data: [DONE]\n\n"])
      )
    );

    const events = [];
    await streamChat({ message: "hi", onEvent: (e) => events.push(e) });
    expect(events).toHaveLength(1);
  });

  it("reassembles a frame split across chunks", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse(['data: {"type":"tok', 'en","content":"split"}\n\n', "data: [DONE]\n\n"])
      )
    );

    const events = [];
    await streamChat({ message: "hi", onEvent: (e) => events.push(e) });
    expect(events).toEqual([{ type: "token", content: "split" }]);
  });

  it("raises a typed error on a non-ok response", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ detail: "rate limit exceeded for chat" }, 429))
    );
    await expect(streamChat({ message: "hi", onEvent: () => {} })).rejects.toThrow(
      "rate limit exceeded for chat"
    );
  });
});

describe("waitForDocument", () => {
  it("resolves once indexing completes", async () => {
    tokens.set({ access_token: "a" });
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(jsonResponse({ id: "d1", status: "processing", filename: "a.md" }))
        .mockResolvedValueOnce(jsonResponse({ id: "d1", status: "ready", filename: "a.md" }))
    );

    const doc = await waitForDocument("d1", { intervalMs: 1 });
    expect(doc.status).toBe("ready");
  });

  it("throws with the server's reason when indexing fails", async () => {
    tokens.set({ access_token: "a" });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse({ id: "d1", status: "failed", filename: "a.pdf", error: "PDF needs OCR" })
      )
    );

    await expect(waitForDocument("d1", { intervalMs: 1 })).rejects.toThrow("PDF needs OCR");
  });

  it("gives up rather than polling forever", async () => {
    tokens.set({ access_token: "a" });
    // A fresh Response per call: a body can only be read once, so a shared
    // mockResolvedValue would fail on the second poll for the wrong reason.
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse({ id: "d1", status: "processing", filename: "a.md" }))
    );

    await expect(waitForDocument("d1", { intervalMs: 1, timeoutMs: 5 })).rejects.toThrow(
      "taking too long"
    );
  });
});
