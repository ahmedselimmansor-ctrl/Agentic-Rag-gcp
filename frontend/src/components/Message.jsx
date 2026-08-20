import { useState } from "react";
import Markdown from "react-markdown";

export default function Message({ message }) {
  const sources = message.sources || [];
  const web = message.web || [];
  const [copied, setCopied] = useState(false);
  const isUser = message.role === "user";

  return (
    <article className={`msg ${message.role}`}>
      {!isUser && <div className="avatar">L</div>}
      <div className="bubble">
        <div className="md">
          {isUser ? (
            <p>{message.content}</p>
          ) : (
            <Markdown
              components={{
                a: ({ href, children }) => (
                  <a href={href} target="_blank" rel="noreferrer">
                    {children}
                  </a>
                ),
              }}
            >
              {message.content || ""}
            </Markdown>
          )}
          {message.streaming && <span className="caret" />}
        </div>
        {!!web.length && (
          <div className="sources">
            <div className="src-label">Web search</div>
            {web.map((w, i) => (
              <a key={w.url || i} className="src link" href={w.url} target="_blank" rel="noreferrer">
                [W{i + 1}] {w.title || w.url}
              </a>
            ))}
          </div>
        )}
        {!!sources.length && (
          <div className="sources">
            <div className="src-label">Similar passages</div>
            {sources.map((s, i) => (
              <details key={s.chunk_id || i} className="src">
                <summary>
                  [{s.n || i + 1}] {s.filename || "passage"} {s.score != null ? `· ${Number(s.score).toFixed(3)}` : ""}
                </summary>
                <p>{s.content}</p>
              </details>
            ))}
          </div>
        )}
        {!isUser && message.content && !message.streaming && (
          <button
            className="copy"
            type="button"
            onClick={() => {
              navigator.clipboard.writeText(message.content).then(() => {
                setCopied(true);
                setTimeout(() => setCopied(false), 1200);
              }).catch(() => {});
            }}
          >
            {copied ? "Copied" : "Copy"}
          </button>
        )}
      </div>
    </article>
  );
}
