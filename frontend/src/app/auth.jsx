import { useCallback, useEffect, useState } from "react";
import { Navigate } from "react-router";
import { LoaderCircle } from "lucide-react";

import { logout as apiLogout, me as apiMe } from "@/services/api/auth.js";
import { ApiError } from "@/services/api/client.js";
import { isSupabaseConfigured, supabase } from "@/lib/supabase.js";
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
    offline: data.offline === true,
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
      return { status: "in", error: "" };
    } catch (err) {
      if (err instanceof ApiError && err.isAuth) {
        setUser(null);
        setAuthError("");
        setStatus("out");
        return {
          status: "out",
          error: err.message || "Session verification failed. Please try again.",
        };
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
        return { status: "out", error: message };
      }
      const message =
        err instanceof Error && err.message
          ? err.message
          : "Session verification failed. Please try again.";
      setStatus("error");
      return { status: "error", error: message };
    }
  }, []);

  useEffect(() => {
    let cancelled = false;

    async function init() {
      if (!isSupabaseConfigured()) {
        // Offline build (run_local.py): the local server needs no login.
        const res = await hydrateFromBackend();
        if (cancelled || res.status === "in") return;
        if (!cancelled) {
          setUser(null);
          setAuthError(
            "Authentication is not configured. Set VITE_SUPABASE_URL and VITE_SUPABASE_PUBLISHABLE_KEY."
          );
          setStatus("out");
        }
        return;
      }

      const { data, error } = await supabase.auth.getSession();
      if (cancelled) return;
      if (error || !data?.session) {
        setUser(null);
        setStatus("out");
        return;
      }
      await hydrateFromBackend();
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
    if (!isSupabaseConfigured()) {
      throw new Error(
        "Authentication is not configured. Set VITE_SUPABASE_URL and VITE_SUPABASE_PUBLISHABLE_KEY."
      );
    }
    const { error } = await supabase.auth.signInWithPassword({
      email: identifier,
      password,
    });
    if (error) {
      throw new Error(error.message || "Incorrect email or password.");
    }
    const outcome = await hydrateFromBackend();
    if (outcome.status !== "in") {
      throw new Error(outcome.error || "Session verification failed. Please try again.");
    }
    return { ok: true, redirect: next || "/" };
  }, [hydrateFromBackend]);

  const logout = useCallback(async () => {
    if (user?.offline) return; // offline: there is no account to sign out of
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
  }, [user]);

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
 * Route guard: unauthenticated visitors are redirected to /login.
 */
function SlowServerHint() {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const id = setTimeout(() => setSlow(true), 4000);
    return () => clearTimeout(id);
  }, []);
  if (!slow) return null;
  return (
    <p className="mt-2 max-w-xs text-center text-xs text-slate-400">
      Waking up the server — this can take up to a minute after it's been idle.
    </p>
  );
}

export function RequireAuth({ children }) {
  const { status } = useAuth();

  if (status === "loading") {
    return (
      <div
        className="flex min-h-svh flex-col items-center justify-center bg-[#F8FAFC] p-6 text-slate-600"
        aria-busy="true"
        aria-label="Loading"
      >
        <LoaderCircle className="size-6 animate-spin text-[#0F172A]" aria-hidden="true" />
        <p className="mt-3 text-xs font-medium tracking-wide text-slate-500">
          Checking session…
        </p>
        <SlowServerHint />
      </div>
    );
  }

  if (status === "error") {
    return (
      <div className="flex min-h-svh items-center justify-center bg-[#F8FAFC] p-6">
        <p className="max-w-sm text-center text-sm text-slate-600">
          Could not reach the server. Check your connection and reload the page.
        </p>
      </div>
    );
  }

  if (status !== "in") {
    return <Navigate to="/login" replace />;
  }

  return children;
}
