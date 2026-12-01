import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api, refreshSession } from "./api";
import type { Me } from "./types";

type AuthState = {
  me: Me | null;
  loading: boolean;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
};

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    api
      .get<Me>("/api/auth/me")
      .catch(async () => ((await refreshSession()) ? api.get<Me>("/api/auth/me") : null))
      .then((m) => setMe(m ?? null))
      .catch(() => setMe(null))
      .finally(() => setLoading(false));

    const onLoggedOut = () => setMe(null);
    window.addEventListener("koi:logged-out", onLoggedOut);
    return () => window.removeEventListener("koi:logged-out", onLoggedOut);
  }, []);

  const login = useCallback(async (username: string, password: string) => {
    setMe(await api.post<Me>("/api/auth/login", { username, password }));
  }, []);

  const logout = useCallback(async () => {
    await api.post("/api/auth/logout").catch(() => undefined);
    setMe(null);
  }, []);

  return <AuthContext.Provider value={{ me, loading, login, logout }}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth fora do AuthProvider");
  return ctx;
}
