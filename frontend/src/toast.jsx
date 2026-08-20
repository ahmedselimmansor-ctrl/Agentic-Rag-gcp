import { createContext, useCallback, useContext, useMemo, useRef, useState } from "react";

const ToastContext = createContext(null);

let _id = 0;

export function ToastProvider({ children }) {
  const [toasts, setToasts] = useState([]);
  const timers = useRef(new Map());

  const dismiss = useCallback((id) => {
    const t = timers.current.get(id);
    if (t) clearTimeout(t);
    timers.current.delete(id);
    setToasts((prev) => prev.filter((x) => x.id !== id));
  }, []);

  const push = useCallback(
    (type, message, ms = 3200) => {
      if (!message) return;
      const id = ++_id;
      setToasts((prev) => [...prev.slice(-4), { id, type, message }]);
      if (ms > 0) {
        timers.current.set(id, setTimeout(() => dismiss(id), ms));
      }
    },
    [dismiss]
  );

  const confirm = useCallback((message, onYes) => {
    const id = ++_id;
    setToasts((prev) => [
      ...prev.filter((x) => x.type !== "confirm"),
      { id, type: "confirm", message, onYes },
    ]);
  }, []);

  const api = useMemo(
    () => ({
      success: (m, ms) => push("success", m, ms),
      error: (m, ms) => push("error", m, ms ?? 4500),
      info: (m, ms) => push("info", m, ms),
      confirm,
    }),
    [push, confirm]
  );

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div className="toast-stack" aria-live="polite">
        {toasts.map((t) =>
          t.type === "confirm" ? (
            <div key={t.id} className="toast toast-confirm">
              <span className="toast-dot" />
              <span className="toast-msg">{t.message}</span>
              <div className="toast-actions">
                <button type="button" className="toast-btn" onClick={() => dismiss(t.id)}>
                  Cancel
                </button>
                <button
                  type="button"
                  className="toast-btn toast-btn-yes"
                  onClick={() => {
                    dismiss(t.id);
                    t.onYes?.();
                  }}
                >
                  Delete
                </button>
              </div>
            </div>
          ) : (
            <div key={t.id} className={`toast toast-${t.type}`} onClick={() => dismiss(t.id)}>
              <span className="toast-dot" />
              <span className="toast-msg">{t.message}</span>
            </div>
          )
        )}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast() {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error("useToast must be inside ToastProvider");
  return ctx;
}
