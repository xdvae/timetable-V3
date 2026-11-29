import { useState } from "react";
import { Link, Navigate, useNavigate } from "react-router";
import { LoaderCircle } from "lucide-react";

import { AuthLayout } from "@/components/auth/AuthLayout.jsx";
import { PasswordInput } from "@/components/auth/PasswordInput.jsx";
import { useAuth } from "@/hooks/use-auth.js";
import { supabase } from "@/lib/supabase.js";

export function SignUpPage() {
  const { status, refresh } = useAuth();
  const navigate = useNavigate();

  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [checkEmail, setCheckEmail] = useState(false);
  const [resendMessage, setResendMessage] = useState("");
  const [resending, setResending] = useState(false);

  if (status === "in") {
    return <Navigate to="/" replace />;
  }

  async function handleSignUp(e) {
    e.preventDefault();
    if (isSubmitting) return;

    const trimmedName = fullName.trim();
    const trimmedEmail = email.trim();
    if (!trimmedName) {
      setError("Please enter your full name.");
      return;
    }
    if (!trimmedEmail || !trimmedEmail.includes("@")) {
      setError("Please enter a valid email address.");
      return;
    }
    if (password.length < 8) {
      setError("Password must be at least 8 characters.");
      return;
    }
    if (password !== confirmPassword) {
      setError("Passwords do not match.");
      return;
    }

    if (!supabase) {
      setError("Supabase authentication is not configured in this environment.");
      return;
    }

    setError("");
    setIsSubmitting(true);
    try {
      const { data, error: sbErr } = await supabase.auth.signUp({
        email: trimmedEmail,
        password,
        options: {
          data: { full_name: trimmedName },
          emailRedirectTo: `${window.location.origin}/login`,
        },
      });
      if (sbErr) {
        setError(sbErr.message || "Could not create account.");
        return;
      }
      if (!data?.session) {
        setCheckEmail(true);
        return;
      }
      await refresh();
      navigate("/", { replace: true });
    } catch (err) {
      setError(err?.message || "Could not create account.");
    } finally {
      setIsSubmitting(false);
    }
  }

  async function handleResend() {
    if (!supabase || resending) return;
    setResending(true);
    setResendMessage("");
    try {
      const { error: sbErr } = await supabase.auth.resend({
        type: "signup",
        email: email.trim(),
      });
      if (sbErr) {
        setResendMessage(sbErr.message || "Could not resend verification email.");
      } else {
        setResendMessage("Verification email sent.");
      }
    } finally {
      setResending(false);
    }
  }

  if (checkEmail) {
    return (
      <AuthLayout>
        <div className="space-y-4">
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Check your email to verify your account
          </h1>
          <p className="text-sm text-slate-600 leading-relaxed">
            We sent a verification link to <span className="font-medium text-slate-900">{email.trim()}</span>.
            Open the link in that email to activate your account and sign in to UniSchedule.
          </p>

          {resendMessage ? (
            <div className="rounded-lg border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-sm text-slate-700">
              {resendMessage}
            </div>
          ) : null}

          <button
            type="button"
            onClick={handleResend}
            disabled={resending}
            className="w-full h-11 rounded-lg border border-slate-300 bg-white hover:bg-slate-50 text-slate-900 text-sm font-medium transition cursor-pointer disabled:opacity-50"
          >
            {resending ? "Resending…" : "Resend verification email"}
          </button>

          <p className="text-sm text-slate-600">
            <Link
              to="/login"
              className="font-medium text-[#14213D] underline underline-offset-4 hover:text-slate-900"
            >
              Back to sign in
            </Link>
          </p>
        </div>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout>
      <div className="mb-7">
        <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
          Create an account
        </h1>
        <p className="mt-1.5 text-sm text-slate-600">
          Already have an account?{" "}
          <Link
            to="/login"
            className="font-medium text-[#14213D] underline underline-offset-4 hover:text-slate-900"
          >
            Sign in
          </Link>
        </p>
      </div>

      <form onSubmit={handleSignUp} className="space-y-4" noValidate>
        <div>
          <label htmlFor="signup-name" className="block text-sm font-medium text-slate-800 mb-1.5">
            Full name
          </label>
          <input
            id="signup-name"
            type="text"
            autoComplete="name"
            autoFocus
            placeholder="Dr. A. Sharma"
            value={fullName}
            disabled={isSubmitting}
            onChange={(e) => {
              setFullName(e.target.value);
              if (error) setError("");
            }}
            className="w-full h-11 rounded-lg border border-slate-300 bg-white px-3.5 text-sm text-slate-900 placeholder:text-slate-400 transition focus:outline-none focus:ring-2 focus:ring-[#14213D]/20 focus:border-[#14213D] disabled:cursor-not-allowed disabled:bg-slate-50"
          />
        </div>

        <div>
          <label htmlFor="signup-email" className="block text-sm font-medium text-slate-800 mb-1.5">
            Email
          </label>
          <input
            id="signup-email"
            type="email"
            autoComplete="email"
            placeholder="you@institution.edu"
            value={email}
            disabled={isSubmitting}
            onChange={(e) => {
              setEmail(e.target.value);
              if (error) setError("");
            }}
            className="w-full h-11 rounded-lg border border-slate-300 bg-white px-3.5 text-sm text-slate-900 placeholder:text-slate-400 transition focus:outline-none focus:ring-2 focus:ring-[#14213D]/20 focus:border-[#14213D] disabled:cursor-not-allowed disabled:bg-slate-50"
          />
        </div>

        <div>
          <label htmlFor="signup-password" className="block text-sm font-medium text-slate-800 mb-1.5">
            Password
          </label>
          <PasswordInput
            id="signup-password"
            autoComplete="new-password"
            placeholder="At least 8 characters"
            value={password}
            disabled={isSubmitting}
            onChange={(e) => {
              setPassword(e.target.value);
              if (error) setError("");
            }}
          />
        </div>

        <div>
          <label htmlFor="signup-confirm" className="block text-sm font-medium text-slate-800 mb-1.5">
            Confirm password
          </label>
          <PasswordInput
            id="signup-confirm"
            autoComplete="new-password"
            placeholder="Re-enter your password"
            value={confirmPassword}
            disabled={isSubmitting}
            showLabel="Show confirm password"
            hideLabel="Hide confirm password"
            onChange={(e) => {
              setConfirmPassword(e.target.value);
              if (error) setError("");
            }}
          />
        </div>

        {error ? (
          <div
            role="alert"
            className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-700"
          >
            {error}
          </div>
        ) : null}

        <button
          type="submit"
          disabled={isSubmitting}
          className="w-full h-11 mt-1 rounded-lg bg-[#0F172A] hover:bg-[#1E293B] text-white text-sm font-medium transition flex items-center justify-center gap-2 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {isSubmitting ? (
            <>
              <LoaderCircle className="size-4 animate-spin" aria-hidden="true" />
              Creating account…
            </>
          ) : (
            "Create account"
          )}
        </button>
      </form>
    </AuthLayout>
  );
}
