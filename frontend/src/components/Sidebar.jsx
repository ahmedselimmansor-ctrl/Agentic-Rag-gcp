import { useRef, useState } from "react";
import useClickOutside from "../hooks/useClickOutside.js";
import { useToast } from "../toast.jsx";

export default function Sidebar({
  chats,
  activeId,
  open,
  user,
  onToggle,
  onNew,
  onSelect,
  onDelete,
  onRename,
  onSignOut,
}) {
  const toast = useToast();
  const [editing, setEditing] = useState(null);
  const [draft, setDraft] = useState("");
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef(null);
  useClickOutside(menuRef, () => setMenuOpen(false));

  return (
    <aside className={`sidebar ${open ? "" : "hidden"}`} aria-hidden={!open}>
      <div className="side-top">
        <div className="brand">
          <span className="orb" />
          Luna
        </div>
        <button className="icon-btn" onClick={onToggle} title="Collapse sidebar" type="button">
          «
        </button>
      </div>

      <button className="new-btn" onClick={onNew} type="button">
        <span>+</span> New chat
      </button>

      <div className="hist-label">History</div>
      <div className="hist">
        {chats.map((c) => (
          <div key={c.id} className={`hist-item ${c.id === activeId ? "active" : ""}`}>
            {editing === c.id ? (
              <input
                className="hist-edit"
                value={draft}
                autoFocus
                aria-label="Chat title"
                onChange={(e) => setDraft(e.target.value)}
                onBlur={() => {
                  if (draft.trim()) onRename(c.id, draft.trim());
                  setEditing(null);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") e.currentTarget.blur();
                  if (e.key === "Escape") setEditing(null);
                }}
              />
            ) : (
              <button
                className="hist-title"
                type="button"
                onClick={() => onSelect(c.id)}
                onDoubleClick={() => {
                  setEditing(c.id);
                  setDraft(c.title || "New chat");
                }}
                title="Double-click to rename"
              >
                {c.title || "New chat"}
              </button>
            )}
            <button
              className="hist-del"
              title="Delete"
              type="button"
              aria-label={`Delete ${c.title || "New chat"}`}
              onClick={() =>
                toast.confirm(`Delete “${c.title || "New chat"}”?`, () => onDelete(c.id))
              }
            >
              ×
            </button>
          </div>
        ))}
        {!chats.length && <p className="muted">No conversations yet</p>}
      </div>

      {user && (
        <div className="side-user" ref={menuRef}>
          <button
            className="user-btn"
            type="button"
            onClick={() => setMenuOpen((v) => !v)}
            aria-expanded={menuOpen}
            aria-haspopup="menu"
          >
            <span className="user-avatar" aria-hidden="true">
              {(user.display_name || user.email || "?").charAt(0).toUpperCase()}
            </span>
            <span className="user-name">{user.display_name || user.email}</span>
          </button>
          {menuOpen && (
            <div className="menu user-menu" role="menu">
              <span className="user-email" title={user.email}>
                {user.email}
              </span>
              {user.role === "admin" && <span className="badge">admin</span>}
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setMenuOpen(false);
                  onSignOut();
                }}
              >
                Sign out
              </button>
            </div>
          )}
        </div>
      )}
    </aside>
  );
}
