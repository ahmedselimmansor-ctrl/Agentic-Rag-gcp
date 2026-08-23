import { useState } from "react";
import { useAuth } from "../auth.jsx";

// Mirrors the server policy in app.core.security so the user is told before a
// round trip, not after a 400.
const MIN_PASSWORD = 12;

function passwordProblem(password) {
  if (password.length < MIN_PASSWORD) {
    return `Use at least ${MIN_PASSWORD} characters`;
  }
  const classes = [
    /[a-z]/.test(password),
    /[A-Z]/.test(password),
    /[0-9]/.test(password),
    /[^a-zA-Z0-9]/.test(password),
  ].filter(Boolean).length;
  if (classes < 3) {
    return "Mix at least three of: lowercase, uppercase, numbers, symbols";
  }
  return "";
}

export default function Login() {
  const { config, signIn, signUp } = useAuth();
  const [mode, setMode] = useState("signin");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const registering = mode === "signup";
  const registrationOpen = config?.registration_open !== false;
  const liveProblem = registering && password ? passwordProblem(password) : "";

  async function submit(event) {
    event.preventDefault();
    setError("");

    if (registering) {
      const problem = passwordProblem(password);
      if (problem) {
        setError(problem);
        return;
      }
    }

    setBusy(true);
    try {
      if (registering) {
        await signUp(email, password, displayName);
      } else {
        await signIn(email, password);
      }
    } catch (err) {
      setError(err.message || "Something went wrong");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="auth-shell">
      <form className="auth-card" onSubmit={submit}>
        <div className="brand auth-brand">
          <span className="orb" />
          Luna
        </div>
        <h1>{registering ? "Create an account" : "Sign in"}</h1>

        {config && !config.generation_enabled && (
          <p className="auth-notice" role="status">
            This server has no generation key configured, so replies are
            retrieval-only and clearly labelled as offline.
          </p>
        )}

        <label htmlFor="email">Email</label>
        <input
          id="email"
          type="email"
          autoComplete="email"
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
        />

        {registering && (
          <>
            <label htmlFor="displayName">Name (optional)</label>
            <input
              id="displayName"
              type="text"
              autoComplete="name"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
            />
          </>
        )}

        <label htmlFor="password">Password</label>
        <input
          id="password"
          type="password"
          autoComplete={registering ? "new-password" : "current-password"}
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          aria-describedby={liveProblem ? "password-hint" : undefined}
        />
        {liveProblem && (
          <p id="password-hint" className="auth-hint">
            {liveProblem}
          </p>
        )}

        {error && (
          <p className="auth-error" role="alert">
            {error}
          </p>
        )}

        <button className="auth-submit" type="submit" disabled={busy}>
          {busy ? "Working…" : registering ? "Create account" : "Sign in"}
        </button>

        {registrationOpen ? (
          <button
            className="auth-switch"
            type="button"
            onClick={() => {
              setMode(registering ? "signin" : "signup");
              setError("");
            }}
          >
            {registering ? "I already have an account" : "Create an account"}
          </button>
        ) : (
          !registering && <p className="auth-hint">Registration is closed on this server.</p>
        )}
      </form>
    </div>
  );
}
