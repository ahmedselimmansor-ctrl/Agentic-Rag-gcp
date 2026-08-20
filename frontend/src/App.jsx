import { useEffect, useState } from "react";
import Sidebar from "./components/Sidebar.jsx";
import Chat from "./components/Chat.jsx";
import { createChat, deleteChat, listChats, listMessages, renameChat } from "./api.js";
import { useToast } from "./toast.jsx";

const mobile = () => typeof window !== "undefined" && window.innerWidth <= 800;

export default function App() {
  const toast = useToast();
  const [chats, setChats] = useState([]);
  const [activeId, setActiveId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [sidebarOpen, setSidebarOpen] = useState(() => !mobile());

  async function refreshChats() {
    const rows = await listChats();
    setChats(rows);
    return rows;
  }

  useEffect(() => {
    refreshChats().catch((e) => toast.error(e.message));
  }, []);

  async function openChat(id) {
    setActiveId(id);
    try {
      const msgs = await listMessages(id);
      setMessages(
        msgs.map((m) => ({
          id: m.id,
          role: m.role,
          content: m.content,
          sources: m.sources?.items || (Array.isArray(m.sources) ? m.sources : []),
          web: m.sources?.web || [],
        }))
      );
    } catch (e) {
      toast.error(e.message);
    }
  }

  function closeIfMobile() {
    if (mobile()) setSidebarOpen(false);
  }

  async function onNew() {
    try {
      const chat = await createChat();
      await refreshChats();
      setActiveId(chat.id);
      setMessages([]);
      closeIfMobile();
    } catch (e) {
      toast.error(e.message);
    }
  }

  async function onDelete(id) {
    try {
      await deleteChat(id);
      toast.success("Chat deleted");
    } catch (e) {
      toast.error(e.message);
      return;
    }
    const rows = await refreshChats();
    if (activeId === id) {
      const next = rows[0];
      if (next) openChat(next.id);
      else {
        setActiveId(null);
        setMessages([]);
      }
    }
  }

  async function onRename(id, title) {
    try {
      const updated = await renameChat(id, title);
      setChats((prev) => prev.map((c) => (c.id === id ? { ...c, title: updated.title } : c)));
    } catch (e) {
      toast.error(e.message);
    }
  }

  return (
    <div className={`shell ${sidebarOpen ? "" : "collapsed"}`}>
      <Sidebar
        chats={chats}
        activeId={activeId}
        open={sidebarOpen}
        onToggle={() => setSidebarOpen((v) => !v)}
        onNew={onNew}
        onSelect={(id) => {
          openChat(id);
          closeIfMobile();
        }}
        onDelete={onDelete}
        onRename={onRename}
      />
      {sidebarOpen && <div className="scrim" onClick={() => setSidebarOpen(false)} />}
      {!sidebarOpen && (
        <button className="rail" type="button" onClick={() => setSidebarOpen(true)} title="Open sidebar">
          ☰
        </button>
      )}
      <Chat
        conversationId={activeId}
        messages={messages}
        setMessages={setMessages}
        onConversation={(id, title) => {
          setActiveId(id);
          setChats((prev) => {
            const exists = prev.some((c) => c.id === id);
            if (exists) return prev.map((c) => (c.id === id ? { ...c, title } : c));
            return [{ id, title, updated_at: new Date().toISOString() }, ...prev];
          });
        }}
        onOpenSidebar={() => setSidebarOpen(true)}
      />
    </div>
  );
}
