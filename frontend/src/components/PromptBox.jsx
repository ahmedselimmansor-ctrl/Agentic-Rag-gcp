import { useEffect, useRef, useState } from "react";
import useClickOutside from "../hooks/useClickOutside.js";

export default function PromptBox({ busy, status, onSend, onStop, focusToken, maxChars }) {
  const [text, setText] = useState("");
  const [menu, setMenu] = useState(false);
  const [webSearch, setWebSearch] = useState(false);
  const [files, setFiles] = useState([]);
  const fileRef = useRef(null);
  const imageRef = useRef(null);
  const areaRef = useRef(null);
  const menuRef = useRef(null);
  useClickOutside(menuRef, () => setMenu(false));

  useEffect(() => {
    areaRef.current?.focus();
  }, [focusToken]);

  function addFiles(list, imagesOnly, input) {
    const next = Array.from(list || [])
      .filter((f) => (imagesOnly ? f.type.startsWith("image/") : true))
      .map((file) => ({
        file,
        preview: file.type.startsWith("image/") ? URL.createObjectURL(file) : "",
      }));
    setFiles((prev) => [...prev, ...next]);
    setMenu(false);
    if (input) input.value = "";
  }

  const limit = maxChars || 16000;
  const overLimit = text.length > limit;
  const canSend = Boolean(text.trim() || files.length) && !overLimit;

  async function submit() {
    if (busy || overLimit) return;
    if (!text.trim() && !files.length) return;
    const ok = await onSend({ text, files: files.map((x) => x.file), webSearch });
    if (ok === false) return;
    files.forEach((x) => x.preview && URL.revokeObjectURL(x.preview));
    setText("");
    setFiles([]);
    if (areaRef.current) areaRef.current.style.height = "auto";
  }


  return (
    <div className="composer-wrap">
      {!!files.length && (
        <div className="chips">
          {files.map((item, i) => (
            <span key={`${item.file.name}-${i}`} className="chip">
              {item.preview && <img src={item.preview} alt="" />}
              <span>{item.file.name}</span>
              <button
                type="button"
                aria-label="Remove"
                onClick={() => {
                  if (item.preview) URL.revokeObjectURL(item.preview);
                  setFiles(files.filter((_, j) => j !== i));
                }}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      )}
      <div className="composer">
        <div className="plus-wrap" ref={menuRef}>
          <button className="plus" onClick={() => setMenu((v) => !v)} title="Add file or image" type="button">
            +
          </button>
          {menu && (
            <div className="menu">
              <button type="button" onClick={() => fileRef.current.click()}>Add file</button>
              <button type="button" onClick={() => imageRef.current.click()}>Add image</button>
            </div>
          )}
        </div>
        <textarea
          ref={areaRef}
          rows={1}
          placeholder="Ask Luna…"
          value={text}
          disabled={busy}
          onChange={(e) => {
            setText(e.target.value);
            e.target.style.height = "auto";
            e.target.style.height = `${Math.min(e.target.scrollHeight, 180)}px`;
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              submit();
            }
          }}
        />
        <button
          type="button"
          className={`web-btn ${webSearch ? "on" : ""}`}
          title="Toggle web search"
          onClick={() => setWebSearch((v) => !v)}
        >
          Web
        </button>
        {busy ? (
          <button className="send stop" type="button" onClick={onStop} title="Stop">
            ■
          </button>
        ) : (
          <button className="send" type="button" onClick={submit} disabled={!canSend} title="Send">
            ↑
          </button>
        )}
      </div>
      <div className="hint">
        {webSearch && <span className="tag">web search</span>}
        {status && <span className="status">{status}</span>}
        {!status && !overLimit && <span>Enter to send · Shift+Enter for a new line</span>}
        {overLimit && (
          <span className="error" role="alert">
            {text.length.toLocaleString()} / {limit.toLocaleString()} characters
          </span>
        )}
      </div>
      <input
        ref={fileRef}
        type="file"
        hidden
        multiple
        accept=".pdf,.docx,.txt,.md,.markdown,.csv,.html,.htm,.json,.png,.jpg,.jpeg,.webp,.gif"
        onChange={(e) => addFiles(e.target.files, false, e.target)}
      />
      <input ref={imageRef} type="file" hidden accept="image/*" multiple onChange={(e) => addFiles(e.target.files, true, e.target)} />
    </div>
  );
}
