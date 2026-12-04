import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import { api, ApiError } from "./api/client";
import type { Me } from "./api/types";

interface AuthState {
  me: Me | null;
  loading: boolean;
  login: (name: string, role: string, openId?: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    api
      .me()
      .then((value) => !cancelled && setMe(value))
      .catch((error) => {
        if (!cancelled && !(error instanceof ApiError && error.status === 401)) {
          console.error("session check failed", error);
        }
      })
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    const onUnauthorized = () => setMe(null);
    window.addEventListener("xq:unauthorized", onUnauthorized);
    return () => window.removeEventListener("xq:unauthorized", onUnauthorized);
  }, []);

  const login = useCallback(async (name: string, role: string, openId?: string) => {
    await api.devLogin({ name, role, open_id: openId || undefined });
    setMe(await api.me());
  }, []);

  const logout = useCallback(async () => {
    await api.logout().catch(() => undefined);
    setMe(null);
  }, []);

  const value = useMemo(
    () => ({ me, loading, login, logout }),
    [me, loading, login, logout],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
