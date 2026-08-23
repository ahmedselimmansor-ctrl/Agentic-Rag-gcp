import { useEffect, useRef, useState } from "react";
import Message from "./Message.jsx";
import PromptBox from "./PromptBox.jsx";
import { createChat, listDocuments, streamChat, uploadFile, waitForDocument } from "../api.js";
import { useAuth } from "../auth.jsx";
import { useToast } from "../toast.jsx";

const SUGGESTIONS = [
  { text: "What is retrieval augmented generation?", web: false },
  { text: "How does pgvector similarity search work?", web: false },
  { text: "Search the web for the latest on agentic RAG", web: true },
];

export default function Chat({
  conversationId,
  messages,
  setMessages,
  onConversation,
  onOpenSidebar,
}) {
  const toast = useToast();
  const { config } = useAuth();
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("");
  const [docs, setDocs] = useState([]);
  const endRef = useRef(null);
  const abortRef = useRef(null);
  const conversationRef = useRef(conversationId);

  useEffect(() => {
    const previous = conversationRef.current;
    conversationRef.current = conversationId;
    // Switching chats mid-stream must stop the old one, or its tokens land in
    // the newly opened conversation.
    if (previous && conversationId && previous !== conversationId) {
      abortRef.current?.abort();
    }
  }, [conversationId]);

  useEffect(() => {
    if (!conversationId) {
      setDocs([]);
      return;
    }
    listDocuments(conversationId)
      .then(setDocs)
      .catch(() => setDocs([]));
  }, [conversationId, messages.length]);

  useEffect(() => {
    const container = endRef.current?.parentElement;
    if (!container) return;
    // Only autoscroll when the user is already near the bottom, so reading
    // back through history is not yanked away by incoming tokens.
    const nearBottom =
      container.scrollHeight - container.scrollTop - container.clientHeight < 160;
    if (nearBottom) endRef.current.scrollIntoView({ block: "end" });
  }, [messages]);

  // Abort any in-flight stream when the component goes away.
  useEffect(() => () => abortRef.current?.abort(), []);

  function stop() {
    abortRef.current?.abort();
  }

  async function ingest(files, conversationIdForUpload) {
    const ids = [];
    for (const file of files) {
      setStatus(`uploading ${file.name}`);
      const doc = await uploadFile(file, conversationIdForUpload);
      // Uploads return 202; the file is not searchable until indexing finishes,
      // so asking before then would retrieve nothing from it.
      if (doc.status !== "ready") {
        setStatus(`indexing ${file.name}`);
        await waitForDocument(doc.id, {
          onTick: () => setStatus(`indexing ${file.name}…`),
        });
      }
      ids.push(doc.id);
      toast.success(`Indexed ${file.name}`);
    }
    return ids;
  }

  async function send({ text, files, webSearch }) {
    if (!text.trim() && !files.length) return false;
    setBusy(true);
    setStatus("preparing");

    let chatId = conversationId;
    if (!chatId) {
      try {
        const chat = await createChat();
        chatId = chat.id;
        onConversation(chat.id, chat.title);
      } catch (e) {
        toast.error(e.message);
        setBusy(false);
        setStatus("");
        return false;
      }
    }

    let documentIds = [];
    try {
      documentIds = await ingest(files, chatId);
    } catch (e) {
      toast.error(e.message);
      setBusy(false);
      setStatus("");
      return false;
    }

    const userText =
      text.trim() ||
      (files.length ? `Describe the attached file${files.length > 1 ? "s" : ""}` : "");
    const userKey = `u-${Date.now()}`;
    const botKey = `a-${Date.now()}`;

    setMessages((m) => [
      ...m,
      { id: userKey, role: "user", content: userText },
      { id: botKey, role: "assistant", content: "", sources: [], web: [], streaming: true },
    ]);

    let answer = "";
    let sources = [];
    let web = [];
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      setStatus("thinking");
      await streamChat({
        conversationId: chatId,
        message: userText,
        webSearch,
        documentIds,
        signal: controller.signal,
        onEvent: (ev) => {
          // Late events from a chat the user has navigated away from.
          if (conversationRef.current && conversationRef.current !== chatId) return;

          switch (ev.type) {
            case "conversation":
              onConversation(ev.id, ev.title);
              break;
            case "status":
              setStatus(ev.content);
              break;
            case "error":
              toast.error(ev.content);
              break;
            case "tool":
              setStatus(ev.name === "web_search" ? `web search ${ev.status}` : ev.name);
              if (ev.status === "running") {
                toast.info(
                  ev.reason === "corrective"
                    ? "Local matches were thin — checking the web"
                    : "Searching the web…"
                );
              }
              if (ev.results) web = ev.results;
              break;
            case "sources":
              sources = ev.sources || [];
              setMessages((m) =>
                m.map((msg) => (msg.id === botKey ? { ...msg, sources, web } : msg))
              );
              break;
            case "token":
              answer += ev.content;
              setMessages((m) =>
                m.map((msg) =>
                  msg.id === botKey
                    ? { ...msg, content: answer, sources, web, streaming: true }
                    : msg
                )
              );
              break;
            case "done":
              setStatus("");
              if (ev.degraded) {
                toast.info("Answered in degraded mode — some providers were unavailable");
              }
              break;
            default:
              break;
          }
        },
      });
    } catch (e) {
      if (e.name !== "AbortError") toast.error(e.message);
    } finally {
      if (!conversationRef.current || conversationRef.current === chatId) {
        setMessages((m) =>
          m.map((msg) => (msg.id === botKey ? { ...msg, streaming: false, web } : msg))
        );
      }
      setBusy(false);
      setStatus("");
      abortRef.current = null;
    }
    return true;
  }

  const offline = config && !config.generation_enabled;

  return (
    <main className="main">
      <header className="topbar">
        <button
          className="icon-btn mobile"
          onClick={onOpenSidebar}
          aria-label="Open sidebar"
          type="button"
        >
          ☰
        </button>
        {/* Reflects what the server is actually configured with, rather than a
            hardcoded label that can drift from reality. */}
        <span className="model">{offline ? "Offline mode" : "Luna"}</span>
        {offline && (
          <span className="badge warn" title="No generation key configured on the server">
            retrieval only
          </span>
        )}
        {!!docs.length && (
          <span className="docs-count">
            {docs.length} file{docs.length > 1 ? "s" : ""}
          </span>
        )}
      </header>

      <section className="thread">
        {!messages.length && (
          <div className="empty">
            <div className="orb lg" />
            <h1>What do you want to know?</h1>
            <p>Upload files, search the web, or ask from your knowledge base.</p>
            <div className="suggestions">
              {SUGGESTIONS.map((s) => (
                <button
                  key={s.text}
                  className="suggest"
                  type="button"
                  disabled={busy}
                  onClick={() => send({ text: s.text, files: [], webSearch: s.web })}
                >
                  {s.text}
                </button>
              ))}
            </div>
          </div>
        )}
        {messages.map((m) => (
          <Message key={m.id} message={m} />
        ))}
        <div ref={endRef} />
      </section>

      <PromptBox
        busy={busy}
        status={status}
        onSend={send}
        onStop={stop}
        focusToken={conversationId}
        maxChars={config?.max_message_chars}
      />
    </main>
  );
}
