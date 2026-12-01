import { useState } from "react";
import { LoaderCircle } from "lucide-react";

import { AuthLayout } from "@/components/auth/AuthLayout.jsx";
import { PasswordInput } from "@/components/auth/PasswordInput.jsx";
import { FieldError, MutationFailure } from "@/components/feedback/mutation.jsx";
import { useAuth } from "@/hooks/use-auth.js";
import { useMutation } from "@/hooks/use-mutation.js";
import { useToast } from "@/hooks/use-toast.js";
import { isSupabaseConfigured, supabase } from "@/lib/supabase.js";
import { changePassword } from "@/services/api/auth.js";

function PasswordField({ id, label, help, value, onChange, fieldError, disabled }) {
  return (
    <div>
      <label htmlFor={id} className="mb-1.5 block text-sm font-medium text-slate-800">
        {label}
      </label>
      <PasswordInput
        id={id}
        required
        minLength={8}
        autoComplete={id === "current_password" ? "current-password" : "new-password"}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
        aria-describedby={fieldError ? `${id}-error` : undefined}
        showLabel={`Show ${label.toLowerCase()}`}
        hideLabel={`Hide ${label.toLowerCase()}`}
      />
      {help ? <p className="mt-1.5 text-xs text-slate-500">{help}</p> : null}
      <FieldError id={`${id}-error`} message={fieldError} />
    </div>
  );
}

export function ChangePasswordPage() {
  const toast = useToast();
  const { user } = useAuth();
  const { execute, isSubmitting, error, fieldErrors } = useMutation(async ({
    currentPassword: cur,
    newPassword: nextPwd,
    confirmPassword: confirmPwd,
  }) => {
    if (isSupabaseConfigured()) {
      if (nextPwd.length < 8) {
        throw new Error("New password must be at least 8 characters.");
      }
      if (nextPwd !== confirmPwd) {
        throw new Error("New password and confirmation don't match.");
      }
      if (!cur) {
        throw new Error("Enter your current password.");
      }
      // Re-verify the current password before allowing the change, so an
      // unattended signed-in browser can't be used to take over the account.
      const email = user?.email;
      if (email) {
        const { error: verifyErr } = await supabase.auth.signInWithPassword({ email, password: cur });
        if (verifyErr) {
          throw new Error("Current password is incorrect.");
        }
      }
      const { error: sbErr } = await supabase.auth.updateUser({ password: nextPwd });
      if (sbErr) {
        throw new Error(sbErr.message || "Could not update password.");
      }
      return { ok: true, message: "Password updated." };
    }
    return changePassword({
      currentPassword: cur,
      newPassword: nextPwd,
      confirmPassword: confirmPwd,
    });
  });

  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");

  async function handleSubmit(event) {
    event.preventDefault();
    const result = await execute({
      currentPassword,
      newPassword,
      confirmPassword,
    });
    if (result.ok) {
      toast.success(result.data.message || "Password changed.");
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
    } else if (result.error) {
      toast.error(result.error.message || "Could not change password.");
    }
  }

  return (
    <AuthLayout alignTop>
      <div className="mb-7">
        <h1 className="font-display text-2xl font-semibold tracking-tight text-[#0F172A]">
          Change password
        </h1>
        <p className="mt-1.5 text-sm text-slate-600">
          {user ? `Signed in as ${user.username}.` : "Update your sign-in password."}
        </p>
      </div>

      <form onSubmit={handleSubmit} className="space-y-4">
        <MutationFailure error={error} />
        <PasswordField
          id="current_password"
          label="Current password"
          value={currentPassword}
          onChange={setCurrentPassword}
          fieldError={fieldErrors.current_password}
          disabled={isSubmitting}
        />
        <PasswordField
          id="new_password"
          label="New password"
          help="At least 8 characters."
          value={newPassword}
          onChange={setNewPassword}
          fieldError={fieldErrors.new_password}
          disabled={isSubmitting}
        />
        <PasswordField
          id="confirm_password"
          label="Confirm new password"
          value={confirmPassword}
          onChange={setConfirmPassword}
          fieldError={fieldErrors.confirm_password}
          disabled={isSubmitting}
        />
        <button
          type="submit"
          disabled={isSubmitting}
          className="mt-1 flex h-11 w-full cursor-pointer items-center justify-center gap-2 rounded-lg bg-[#0F172A] text-sm font-medium text-white transition hover:bg-[#1E293B] disabled:cursor-not-allowed disabled:opacity-50"
        >
          {isSubmitting ? (
            <>
              <LoaderCircle className="size-4 animate-spin" aria-hidden="true" />
              Updating password…
            </>
          ) : (
            "Update password"
          )}
        </button>
      </form>
    </AuthLayout>
  );
}
