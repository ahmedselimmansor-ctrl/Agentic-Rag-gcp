import { useState } from "react";
import { useToast } from "../toast.jsx";

export default function Sidebar({ chats, activeId, open, onToggle, onNew, onSelect, onDelete, onRename }) {
  const toast = useToast();
  const [editing, setEditing] = useState(null);
  const [draft, setDraft] = useState("");

  return (
    <aside className={`sidebar ${open ? "" : "hidden"}`}>
      <div className="side-top">
        <div className="brand">
          <span className="orb" />
          Luna
        </div>
        <button className="icon-btn" onClick={onToggle} title="Collapse sidebar">
          «
        </button>
      </div>
      <button className="new-btn" onClick={onNew}>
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
              onClick={() => {
                toast.confirm(`Delete “${c.title || "New chat"}”?`, () => onDelete(c.id));
              }}
            >
              ×
            </button>
          </div>
        ))}
        {!chats.length && <p className="muted">No conversations yet</p>}
      </div>
    </aside>
  );
}
