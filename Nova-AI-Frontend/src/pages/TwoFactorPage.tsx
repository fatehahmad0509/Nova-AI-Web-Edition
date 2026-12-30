import { FormEvent, useState } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import { KeyRound, Loader2 } from "lucide-react";
import { useAppStore } from "../store/useAppStore";
import type { ApiErrorShape } from "../types/api";
import { safeRedirect } from "../lib/safeRedirect";

const CODE_LENGTH = 8;

export default function TwoFactorPage() {
  const verifyTwoFactor = useAppStore((s) => s.verifyTwoFactor);
  const navigate = useNavigate();
  const location = useLocation() as {
    state?: { email?: string; from?: { pathname: string } };
  };
  const email = location.state?.email;

  const [code, setCode] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  // No email in state (direct visit / refresh after state loss): nothing to verify.
  if (!email) return <Navigate to="/login" replace />;

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setFormError(null);
    if (code.length !== CODE_LENGTH) {
      setFormError(`Enter the ${CODE_LENGTH}-digit code from your email.`);
      return;
    }
    setIsSubmitting(true);
    try {
      await verifyTwoFactor(email, code);
      navigate(safeRedirect(location.state?.from?.pathname), { replace: true });
    } catch (err) {
      const apiErr = err as ApiErrorShape;
      if (apiErr.error === "EMAIL_NOT_VERIFIED") {
        navigate("/verify", { state: { email } });
        return;
      }
      setFormError(apiErr.message);
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-bg-main px-4">
      <div className="w-full max-w-sm">
        <div className="mb-8 flex flex-col items-center text-center">
          <img
            src="/logo.jpeg"
            alt="Nova AI logo"
            className="mb-4 h-16 w-16 rounded-2xl object-cover shadow-lg shadow-accent/20"
          />
          <h1 className="text-2xl font-bold text-text-heading">Two-step verification</h1>
          <p className="mt-1 text-sm text-text-secondary">
            We sent an {CODE_LENGTH}-digit sign-in code to {email}
          </p>
        </div>

        <form onSubmit={handleSubmit} noValidate className="space-y-4">
          {formError && (
            <div
              role="alert"
              className="rounded-lg border border-danger/30 bg-danger/10 px-4 py-3 text-sm text-danger"
            >
              {formError}
            </div>
          )}

          <div>
            <label htmlFor="code" className="mb-1.5 block text-sm font-medium text-text-body">
              Sign-in Code
            </label>
            <div className="relative">
              <KeyRound className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-secondary" />
              <input
                id="code"
                type="text"
                inputMode="numeric"
                autoComplete="one-time-code"
                autoFocus
                maxLength={CODE_LENGTH}
                value={code}
                onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
                className="w-full rounded-xl border border-border bg-bg-card py-2.5 pl-10 pr-3 text-sm tracking-[0.3em] text-text-body placeholder:tracking-normal placeholder:text-text-secondary focus:border-accent focus:outline-none"
                placeholder="12345678"
              />
            </div>
          </div>

          <button
            type="submit"
            disabled={isSubmitting}
            className="flex w-full items-center justify-center gap-2 rounded-xl bg-user-gradient py-2.5 text-sm font-semibold text-white transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {isSubmitting && <Loader2 className="h-4 w-4 animate-spin" />}
            Verify and Sign In
          </button>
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
