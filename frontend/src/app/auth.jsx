import { useCallback, useEffect, useState } from "react";
import { Navigate, useLocation } from "react-router";

import { login as apiLogin, logout as apiLogout, me as apiMe } from "@/services/api/auth.js";
import { ApiError } from "@/services/api/client.js";
import { isSupabaseConfigured, supabase } from "@/lib/supabase.js";
import { Skeleton } from "@/components/ui/skeleton.jsx";
import { AuthContext, useAuth } from "@/hooks/use-auth.js";

function normalizeProfile(data) {
  if (!data) return null;
  const email = data.email || data.username || "";
  return {
    id: data.id ?? null,
    email,
    username: data.username || email,
    full_name: data.full_name || email,
    role: data.role || "admin",
    is_active: data.is_active !== false,
  };
}

/**
 * Authentication foundation backed by Supabase Auth (with local session-cookie
 * fallback when Supabase env vars are not configured, e.g. in unit tests).
 */
export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [status, setStatus] = useState("loading"); // loading | in | out | error
  const [authError, setAuthError] = useState("");

  const hydrateFromBackend = useCallback(async () => {
    try {
      const data = await apiMe();
      setUser(normalizeProfile(data));
      setAuthError("");
      setStatus("in");
      return "in";
    } catch (err) {
      if (err instanceof ApiError && err.isAuth) {
        setUser(null);
        setAuthError("");
        setStatus("out");
        return "out";
      }
      if (err instanceof ApiError && err.isForbidden) {
        if (supabase) await supabase.auth.signOut().catch(() => {});
        setUser(null);
        const message =
          err.code === "ACCOUNT_DEACTIVATED"
            ? "This account has been deactivated. Contact an administrator."
            : err.message || "Your account is inactive or not authorized.";
        setAuthError(message);
        setStatus("out");
        return "out";
      }
      setStatus("error");
      return "error";
    }
  }, []);

  useEffect(() => {
    let cancelled = false;

    async function init() {
      if (isSupabaseConfigured()) {
        const { data } = await supabase.auth.getSession();
        if (cancelled) return;
        if (!data?.session) {
          setUser(null);
          setStatus("out");
          return;
        }
      }
      if (!cancelled) {
        await hydrateFromBackend();
      }
    }

    init();

    if (!isSupabaseConfigured()) {
      return () => {
        cancelled = true;
      };
    }

    const { data: sub } = supabase.auth.onAuthStateChange((event, session) => {
      if (cancelled) return;
      if (event === "SIGNED_OUT" || !session) {
        setUser(null);
        setStatus("out");
      } else if (event === "SIGNED_IN" || event === "TOKEN_REFRESHED" || event === "USER_UPDATED") {
        hydrateFromBackend();
      }
    });

    return () => {
      cancelled = true;
      sub?.subscription?.unsubscribe();
    };
  }, [hydrateFromBackend]);

  const login = useCallback(async (identifier, password, next) => {
    setAuthError("");
    if (isSupabaseConfigured()) {
      const { error } = await supabase.auth.signInWithPassword({
        email: identifier,
        password,
      });
      if (error) {
        throw new Error(error.message || "Incorrect email or password.");
      }
      const outcome = await hydrateFromBackend();
      if (outcome !== "in") {
        throw new Error("This account has been deactivated. Contact an administrator.");
      }
      return { ok: true, redirect: next || "/" };
    }

    const data = await apiLogin(identifier, password, next);
    setUser(normalizeProfile(data));
    setStatus("in");
    return data;
  }, [hydrateFromBackend]);

  const logout = useCallback(async () => {
    try {
      if (isSupabaseConfigured()) {
        await supabase.auth.signOut();
      } else {
        await apiLogout();
      }
    } finally {
      setUser(null);
      setAuthError("");
      setStatus("out");
    }
  }, []);

  const role = user?.role || "viewer";
  const value = {
    user,
    role,
    isAdmin: role === "admin",
    canEdit: role === "admin" || role === "coordinator",
    status,
    authError,
    isLoading: status === "loading",
    login,
    logout,
    refresh: hydrateFromBackend,
  };

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

/**
 * Route guard: signed-out users go to /login.
 */
export function RequireAuth({ children }) {
  const { status } = useAuth();
  const location = useLocation();

  if (status === "loading") {
    return (
      <div className="flex min-h-svh items-center justify-center bg-paper p-6" aria-busy="true" aria-label="Loading">
        <div className="w-full max-w-sm space-y-3">
          <Skeleton className="h-8 w-2/3" />
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-4 w-5/6" />
        </div>
      </div>
    );
  }

  if (status === "error") {
    return (
      <div className="flex min-h-svh items-center justify-center bg-paper p-6">
        <p className="max-w-sm text-center text-sm text-muted-foreground">
          Could not reach the server. Check your connection and reload the page.
        </p>
      </div>
    );
  }

  if (status !== "in") {
    const next = encodeURIComponent(location.pathname + location.search);
    return <Navigate to={`/login?next=${next}`} replace />;
  }

  return children;
}
