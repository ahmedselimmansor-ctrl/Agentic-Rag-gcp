import { useCallback, useEffect, useState } from "react";
import Sidebar from "./components/Sidebar.jsx";
import Chat from "./components/Chat.jsx";
import Login from "./components/Login.jsx";
import { createChat, deleteChat, listChats, listMessages, renameChat } from "./api.js";
import { useAuth } from "./auth.jsx";
import { useToast } from "./toast.jsx";

const isMobile = () => typeof window !== "undefined" && window.innerWidth <= 800;

export default function App() {
  const toast = useToast();
  const { user, loading, signOut } = useAuth();
  const [chats, setChats] = useState([]);
  const [activeId, setActiveId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [sidebarOpen, setSidebarOpen] = useState(() => !isMobile());

  const refreshChats = useCallback(async () => {
    const rows = await listChats();
    setChats(rows);
    return rows;
  }, []);

  useEffect(() => {
    if (!user) {
      // Clear another account's data out of memory on sign-out, so it cannot
      // flash on screen if a different user signs in next.
      setChats([]);
      setMessages([]);
      setActiveId(null);
      return;
    }
    refreshChats().catch((e) => toast.error(e.message));
  }, [user, refreshChats, toast]);

  if (loading) {
    return (
      <div className="auth-shell">
        <div className="orb lg" />
      </div>
    );
  }

  if (!user) return <Login />;

  async function openChat(id) {
    setActiveId(id);
    try {
      const rows = await listMessages(id);
      setMessages(
        rows.map((m) => ({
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
    if (isMobile()) setSidebarOpen(false);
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
      if (next) {
        openChat(next.id);
      } else {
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
        user={user}
        onToggle={() => setSidebarOpen((v) => !v)}
        onNew={onNew}
        onSelect={(id) => {
          openChat(id);
          closeIfMobile();
        }}
        onDelete={onDelete}
        onRename={onRename}
        onSignOut={signOut}
      />
      {sidebarOpen && isMobile() && (
        <div className="scrim" onClick={() => setSidebarOpen(false)} />
      )}
      {!sidebarOpen && (
        <button
          className="rail"
          type="button"
          onClick={() => setSidebarOpen(true)}
          title="Open sidebar"
          aria-label="Open sidebar"
        >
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
            if (prev.some((c) => c.id === id)) {
              return prev.map((c) => (c.id === id ? { ...c, title } : c));
            }
            return [{ id, title, updated_at: new Date().toISOString() }, ...prev];
          });
        }}
        onOpenSidebar={() => setSidebarOpen(true)}
      />
    </div>
  );
}
