const API = import.meta.env.VITE_API_URL || "";

async function json(path, opts) {
  const res = await fetch(`${API}${path}`, opts);
  if (!res.ok) {
    const text = await res.text();
    try {
      const body = JSON.parse(text);
      const detail = body.detail ?? body.message;
      const msg = Array.isArray(detail)
        ? detail.map((x) => x.msg || JSON.stringify(x)).join("; ")
        : detail;
      throw new Error(msg || text || res.statusText);
    } catch (e) {
      if (e instanceof SyntaxError) throw new Error(text || res.statusText);
      throw e;
    }
  }
  return res.json();
}

export const listChats = () => json("/api/chats");
export const createChat = () => json("/api/chats", { method: "POST" });
export const deleteChat = (id) => json(`/api/chats/${id}`, { method: "DELETE" });
export const renameChat = (id, title) =>
  json(`/api/chats/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
export const listMessages = (id) => json(`/api/chats/${id}/messages`);
export const listDocuments = (conversationId) =>
  json(`/api/documents${conversationId ? `?conversation_id=${conversationId}` : ""}`);

export async function uploadFile(file, conversationId) {
  const body = new FormData();
  body.append("file", file);
  if (conversationId) body.append("conversation_id", conversationId);
  return json("/api/documents", { method: "POST", body });
}

export async function streamChat({ conversationId, message, webSearch, documentIds, onEvent, signal }) {
  const res = await fetch(`${API}/api/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      conversation_id: conversationId,
      message,
      web_search: webSearch,
      document_ids: documentIds || [],
    }),
    signal,
  });
  if (!res.ok) throw new Error("stream failed");
  if (!res.body) throw new Error("stream not supported");
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  const consume = (chunk) => {
    for (const part of chunk.split("\n\n")) {
      const line = part.split("\n").find((l) => l.startsWith("data: "));
      if (!line) continue;
      const data = line.slice(6);
      if (data === "[DONE]") return true;
      try {
        onEvent(JSON.parse(data));
      } catch {
        /* ignore partial frames */
      }
    }
    return false;
  };
  while (true) {
    const { value, done } = await reader.read();
    if (done) {
      consume(buf + decoder.decode());
      return;
    }
    buf += decoder.decode(value, { stream: true });
    const parts = buf.split("\n\n");
    buf = parts.pop() || "";
    if (consume(parts.join("\n\n"))) return;
  }
}
