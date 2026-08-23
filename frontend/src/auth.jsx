import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import * as api from "./api.js";

const AuthContext = createContext(null);

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [config, setConfig] = useState(null);
  const [loading, setLoading] = useState(true);

  const signOut = useCallback(() => {
    api.logout();
    setUser(null);
  }, []);

  useEffect(() => {
    // Any request that ends in an unrecoverable 401 drops us back to the login
    // screen, from anywhere in the app.
    return api.onUnauthorized(() => setUser(null));
  }, []);

  useEffect(() => {
    let cancelled = false;

    (async () => {
      // Config is public and tells the UI whether to offer registration and
      // whether to warn that the server is running without model keys.
      try {
        const serverConfig = await api.serverConfig();
        if (!cancelled) setConfig(serverConfig);
      } catch {
        if (!cancelled) setConfig(null);
      }

      if (api.tokens.access || api.tokens.refresh) {
        try {
          const current = await api.me();
          if (!cancelled) setUser(current);
        } catch {
          if (!cancelled) api.logout();
        }
      }
      if (!cancelled) setLoading(false);
    })();

    return () => {
      cancelled = true;
    };
  }, []);

  const signIn = useCallback(async (email, password) => {
    await api.login(email, password);
    setUser(await api.me());
  }, []);

  const signUp = useCallback(async (email, password, displayName) => {
    await api.register(email, password, displayName);
    setUser(await api.me());
  }, []);

  const value = useMemo(
    () => ({ user, config, loading, signIn, signUp, signOut }),
    [user, config, loading, signIn, signUp, signOut]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth must be used inside an AuthProvider");
  return context;
}
