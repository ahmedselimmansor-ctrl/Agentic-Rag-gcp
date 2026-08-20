import { useEffect, useRef, useState } from "react";
import Message from "./Message.jsx";
import PromptBox from "./PromptBox.jsx";
import { createChat, listDocuments, streamChat, uploadFile } from "../api.js";
import { useToast } from "../toast.jsx";

const SUGGESTIONS = [
  { text: "What is retrieval augmented generation?", web: false },
  { text: "How does pgvector similarity search work?", web: false },
  { text: "Search the web for the latest on agentic RAG", web: true },
];

export default function Chat({ conversationId, messages, setMessages, onConversation, onOpenSidebar }) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("");
  const [docs, setDocs] = useState([]);
  const endRef = useRef(null);
  const abortRef = useRef(null);
  const cidRef = useRef(conversationId);

  useEffect(() => {
    const prev = cidRef.current;
    cidRef.current = conversationId;
    if (prev && conversationId && prev !== conversationId) {
      abortRef.current?.abort();
    }
  }, [conversationId]);

  useEffect(() => {
    if (!conversationId) {
      setDocs([]);
      return;
    }
    listDocuments(conversationId).then(setDocs).catch(() => setDocs([]));
  }, [conversationId, messages.length]);

  useEffect(() => {
    const el = endRef.current?.parentElement;
    if (!el) return;
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 160;
    if (nearBottom) endRef.current.scrollIntoView({ block: "end" });
  }, [messages]);

  function stop() {
    abortRef.current?.abort();
  }

  async function send({ text, files, webSearch }) {
    if (!text.trim() && !files.length) return false;
    setBusy(true);
    setStatus("thinking");
    let cid = conversationId;
    if (!cid) {
      try {
        const chat = await createChat();
        cid = chat.id;
        onConversation(chat.id, chat.title);
      } catch (e) {
        toast.error(e.message);
        setBusy(false);
        setStatus("");
        return false;
      }
    }
    const docIds = [];
    try {
      for (const file of files) {
        setStatus(`indexing ${file.name}`);
        const doc = await uploadFile(file, cid);
        docIds.push(doc.id);
        toast.success(`Indexed ${file.name}`);
      }
    } catch (e) {
      toast.error(e.message);
      setBusy(false);
      setStatus("");
      return false;
    }
    const userText = text.trim() || (files.length ? `Describe the attached file${files.length > 1 ? "s" : ""}` : "");
    const userId = `u-${Date.now()}`;
    const botId = `a-${Date.now()}`;
    setMessages((m) => [
      ...m,
      { id: userId, role: "user", content: userText },
      { id: botId, role: "assistant", content: "", sources: [], web: [], streaming: true },
    ]);
    let acc = "";
    let sources = [];
    let web = [];
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      await streamChat({
        conversationId: cid,
        message: userText,
        webSearch,
        documentIds: docIds,
        signal: controller.signal,
        onEvent: (ev) => {
          if (cidRef.current && cidRef.current !== cid) return;
          if (ev.type === "conversation") onConversation(ev.id, ev.title);
          if (ev.type === "status") setStatus(ev.content);
          if (ev.type === "error") toast.error(ev.content);
          if (ev.type === "tool") {
            setStatus(ev.name === "web_search" ? `web search ${ev.status}` : ev.name);
            if (ev.status === "running") toast.info("Searching the web…");
            if (ev.results) web = ev.results;
          }
          if (ev.type === "sources") {
            sources = ev.sources || [];
            setMessages((m) => m.map((msg) => (msg.id === botId ? { ...msg, sources, web } : msg)));
          }
          if (ev.type === "token") {
            acc += ev.content;
            setMessages((m) => m.map((msg) => (msg.id === botId ? { ...msg, content: acc, sources, web, streaming: true } : msg)));
          }
          if (ev.type === "done") setStatus("");
        },
      });
    } catch (e) {
      if (e.name !== "AbortError") toast.error(e.message);
    } finally {
      if (!cidRef.current || cidRef.current === cid) {
        setMessages((m) => m.map((msg) => (msg.id === botId ? { ...msg, streaming: false, web } : msg)));
      }
      setBusy(false);
      setStatus("");
      abortRef.current = null;
    }
    return true;
  }

  return (
    <main className="main">
      <header className="topbar">
        <button className="icon-btn mobile" onClick={onOpenSidebar}>
          ☰
        </button>
        <span className="model">GPT-5.6 Luna</span>
        {!!docs.length && <span className="docs-count">{docs.length} file{docs.length > 1 ? "s" : ""}</span>}
      </header>
      <section className="thread">
        {!messages.length && (
          <div className="empty">
            <div className="orb lg" />
            <h1>What do you want to know?</h1>
            <p>Upload files, search the web, or ask from your knowledge base.</p>
            <div className="suggestions">
              {SUGGESTIONS.map((s) => (
                <button key={s.text} className="suggest" disabled={busy} onClick={() => send({ text: s.text, files: [], webSearch: s.web })}>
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
      <PromptBox busy={busy} status={status} onSend={send} onStop={stop} focusToken={conversationId} />
    </main>
  );
}
