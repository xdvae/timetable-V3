import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router";
import { CircleCheck, LoaderCircle, TriangleAlert } from "lucide-react";

import { AuthLayout } from "@/components/auth/AuthLayout.jsx";
import { useAuth } from "@/hooks/use-auth.js";

/**
 * Landing page for the Supabase confirmation link (signup emailRedirectTo).
 * supabase-js picks the session out of the URL automatically
 * (detectSessionInUrl), so by the time this renders the user is usually
 * already signed in. Expired / reused links arrive as ?error=…/#error=….
 */
function readLinkError() {
  const params = new URLSearchParams(
    `${window.location.search.slice(1)}&${window.location.hash.replace(/^#/, "")}`
  );
  const code = params.get("error_code") || params.get("error");
  if (!code) return null;
  const description = (params.get("error_description") || "").replace(/\+/g, " ");
  if (code === "otp_expired") {
    return "This verification link has expired or was already used. Sign in, or sign up again to get a fresh link.";
  }
  return description || "This verification link is invalid.";
}

const CONFETTI = ["#0F172A", "#14213D", "#F59E0B", "#10B981", "#6366F1", "#EC4899"];

export function EmailConfirmedPage() {
  const { status, user } = useAuth();
  const navigate = useNavigate();
  const linkError = useMemo(() => readLinkError(), []);
  const [seconds, setSeconds] = useState(6);
  const signedIn = status === "in";

  // Signed in by the link: count down, then go to the dashboard.
  useEffect(() => {
    if (!signedIn || linkError) return undefined;
    const id = setInterval(() => setSeconds((s) => Math.max(0, s - 1)), 1000);
    return () => clearInterval(id);
  }, [signedIn, linkError]);
  useEffect(() => {
    if (signedIn && !linkError && seconds === 0) navigate("/", { replace: true });
  }, [seconds, signedIn, linkError, navigate]);

  // Strip tokens from the address bar once consumed.
  useEffect(() => {
    if (window.location.hash || window.location.search) {
      window.history.replaceState(null, "", window.location.pathname);
    }
  }, []);

  if (linkError) {
    return (
      <AuthLayout>
        <div className="space-y-4">
          <span className="flex size-12 items-center justify-center rounded-full bg-amber-50 text-amber-600">
            <TriangleAlert className="size-6" aria-hidden="true" />
          </span>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Link didn't work</h1>
          <p className="text-sm leading-relaxed text-slate-600">{linkError}</p>
          <Link
            to="/login"
            className="flex h-11 w-full items-center justify-center rounded-lg bg-[#0F172A] text-sm font-medium text-white transition hover:bg-[#1E293B]"
          >
            Go to sign in
          </Link>
        </div>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout>
      <div className="relative space-y-5 overflow-visible">
        <div className="pointer-events-none absolute -top-6 left-0 right-0 h-0" aria-hidden="true">
          {Array.from({ length: 18 }).map((_, i) => (
            <span
              key={i}
              className="absolute block size-1.5 rounded-[2px] opacity-0 motion-safe:animate-[confetti_1.6s_ease-out_forwards]"
              style={{
                left: `${(i * 53) % 100}%`,
                backgroundColor: CONFETTI[i % CONFETTI.length],
                animationDelay: `${(i % 6) * 70}ms`,
                "--dx": `${((i * 37) % 60) - 30}px`,
              }}
            />
          ))}
        </div>
        <span className="relative flex size-14 items-center justify-center rounded-full bg-emerald-50 text-emerald-600 ring-8 ring-emerald-50/60">
          <CircleCheck className="size-7 motion-safe:animate-[pop_420ms_cubic-bezier(.2,1.4,.4,1)_both]" aria-hidden="true" />
        </span>
        <div className="space-y-2">
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Email verified — you're in! 🎉</h1>
          <p className="text-sm leading-relaxed text-slate-600">
            {user?.email ? (
              <>
                <span className="font-medium text-slate-900">{user.email}</span> is confirmed. Your UniSchedule
                account is ready.
              </>
            ) : (
              "Your email address is confirmed and your UniSchedule account is ready."
            )}
          </p>
        </div>

        {status === "loading" ? (
          <p className="flex items-center gap-2 text-sm text-slate-500" role="status">
            <LoaderCircle className="size-4 animate-spin" aria-hidden="true" />
            Signing you in…
          </p>
        ) : signedIn ? (
          <>
            <Link
              to="/"
              replace
              className="flex h-11 w-full items-center justify-center rounded-lg bg-[#0F172A] text-sm font-medium text-white transition hover:bg-[#1E293B]"
            >
              Go to dashboard
            </Link>
            <p className="text-center text-xs text-slate-500" aria-live="polite">
              Taking you there in {seconds}s…
            </p>
          </>
        ) : (
          <Link
            to="/login"
            className="flex h-11 w-full items-center justify-center rounded-lg bg-[#0F172A] text-sm font-medium text-white transition hover:bg-[#1E293B]"
          >
            Sign in to continue
          </Link>
        )}
      </div>
    </AuthLayout>
  );
}
