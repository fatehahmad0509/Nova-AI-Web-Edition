import { FormEvent, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Eye, EyeOff, KeyRound, Loader2, Lock, Mail } from "lucide-react";
import { useAppStore } from "../store/useAppStore";
import type { ApiErrorShape } from "../types/api";

const CODE_LENGTH = 8;

export default function ForgotPasswordPage() {
  const forgotPassword = useAppStore((s) => s.forgotPassword);
  const resetPassword = useAppStore((s) => s.resetPassword);
  const navigate = useNavigate();

  const [step, setStep] = useState<"email" | "reset">("email");
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [info, setInfo] = useState<string | null>(null);

  const handleEmailSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setFormError(null);
    setInfo(null);
    if (!email) {
      setFormError("Enter your email address.");
      return;
    }
    setIsSubmitting(true);
    try {
      await forgotPassword(email);
      // Same message whether or not the account exists.
      setInfo("If an account exists for this address, a reset code is on its way.");
      setStep("reset");
    } catch (err) {
      setFormError((err as ApiErrorShape).message);
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleResetSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setFormError(null);
    setFieldErrors({});
    setInfo(null);
    if (code.length !== CODE_LENGTH) {
      setFormError(`Enter the ${CODE_LENGTH}-digit code from your email.`);
      return;
    }
    if (password.length < 8) {
      setFieldErrors({ password: "Password must be at least 8 characters." });
      return;
    }
    setIsSubmitting(true);
    try {
      await resetPassword(email, code, password);
      navigate("/login", { replace: true });
    } catch (err) {
      const apiErr = err as ApiErrorShape;
      setFormError(apiErr.message);
      setFieldErrors(apiErr.fieldErrors || {});
    } finally {
      setIsSubmitting(false);
    }
  };

  const inputClass =
    "w-full rounded-xl border border-border bg-bg-card py-2.5 pl-10 pr-3 text-sm text-text-body placeholder:text-text-secondary focus:border-accent focus:outline-none";
  const submitClass =
    "flex w-full items-center justify-center gap-2 rounded-xl bg-user-gradient py-2.5 text-sm font-semibold text-white transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60";

  return (
    <div className="flex min-h-screen items-center justify-center bg-bg-main px-4">
      <div className="w-full max-w-sm">
        <div className="mb-8 flex flex-col items-center text-center">
          <img
            src="/logo.jpeg"
            alt="Nova AI logo"
            className="mb-4 h-16 w-16 rounded-2xl object-cover shadow-lg shadow-accent/20"
          />
          <h1 className="text-2xl font-bold text-text-heading">Reset your password</h1>
          <p className="mt-1 text-sm text-text-secondary">
            {step === "email"
              ? "Enter your email and we'll send you a reset code"
              : `Enter the ${CODE_LENGTH}-digit code sent to ${email} and choose a new password`}
          </p>
        </div>

        <form
          onSubmit={step === "email" ? handleEmailSubmit : handleResetSubmit}
          noValidate
          className="space-y-4"
        >
          {formError && (
            <div
              role="alert"
              className="rounded-lg border border-danger/30 bg-danger/10 px-4 py-3 text-sm text-danger"
            >
              {formError}
            </div>
          )}
          {info && (
            <div
              role="status"
              className="rounded-lg border border-success/30 bg-success/10 px-4 py-3 text-sm text-text-body"
            >
              {info}
            </div>
          )}

          {step === "email" ? (
            <div>
              <label htmlFor="email" className="mb-1.5 block text-sm font-medium text-text-body">
                Email Address
              </label>
              <div className="relative">
                <Mail className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-secondary" />
                <input
                  id="email"
                  type="email"
                  required
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  className={inputClass}
                  placeholder="example@email.com"
                />
              </div>
            </div>
          ) : (
            <>
              <div>
                <label htmlFor="code" className="mb-1.5 block text-sm font-medium text-text-body">
                  Reset Code
                </label>
                <div className="relative">
                  <KeyRound className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-secondary" />
                  <input
                    id="code"
                    type="text"
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    maxLength={CODE_LENGTH}
                    value={code}
                    onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
                    className={`${inputClass} tracking-[0.3em] placeholder:tracking-normal`}
                    placeholder="12345678"
                  />
                </div>
              </div>

              <div>
                <label htmlFor="new-password" className="mb-1.5 block text-sm font-medium text-text-body">
                  New Password
                </label>
                <div className="relative">
                  <Lock className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-secondary" />
                  <input
                    id="new-password"
                    type={showPassword ? "text" : "password"}
                    required
                    autoComplete="new-password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    aria-invalid={Boolean(fieldErrors.password)}
                    aria-describedby={fieldErrors.password ? "new-password-error" : undefined}
                    className={`${inputClass} pr-10`}
                    placeholder="At least 8 characters"
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword((v) => !v)}
                    aria-label={showPassword ? "Hide password" : "Show password"}
                    className="absolute right-3 top-1/2 -translate-y-1/2 text-text-secondary hover:text-text-body"
                  >
                    {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                  </button>
                </div>
                {fieldErrors.password && (
                  <p id="new-password-error" className="mt-1 text-xs text-danger">
                    {fieldErrors.password}
                  </p>
                )}
              </div>
            </>
          )}

          <button type="submit" disabled={isSubmitting} className={submitClass}>
            {isSubmitting && <Loader2 className="h-4 w-4 animate-spin" />}
            {step === "email" ? "Send reset code" : "Reset password"}
          </button>

          {step === "reset" && (
            <button
              type="button"
              onClick={() => {
                setStep("email");
                setFormError(null);
                setFieldErrors({});
                setInfo(null);
                setCode("");
              }}
              className="w-full rounded-xl border border-border py-2.5 text-sm font-medium text-text-body transition hover:bg-bg-card"
            >
              Use a different email or resend code
            </button>
          )}
        </form>

        <p className="mt-6 text-center text-sm text-text-secondary">
          <Link to="/login" className="font-medium text-accent-light hover:underline">
            Back to Sign In
          </Link>
        </p>
      </div>
    </div>
  );
}
