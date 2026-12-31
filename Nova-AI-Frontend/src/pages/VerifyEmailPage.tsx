import { FormEvent, useEffect, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { KeyRound, Loader2, Mail } from "lucide-react";
import { useAppStore } from "../store/useAppStore";
import type { ApiErrorShape } from "../types/api";

const RESEND_SECONDS = 60;
const CODE_LENGTH = 8;

const secondsUntil = (t: number) => Math.max(0, Math.ceil((t - Date.now()) / 1000));

// retryUntil is the absolute deadline LoginPage computed (null: the server gave no wait time), so a
// page refresh does not restart the wait. Returns null once it has passed (stale) so the generic text shows.
function loginNoticeFor(email: string, codeSent: boolean, retryUntil: number | null): string | null {
  const left = retryUntil === null ? null : secondsUntil(retryUntil);
  if (left === 0) return null;
  if (codeSent) return `We sent a new code to ${email}. Any earlier code no longer works.`;
  if (left === null) {
    return "We couldn't send a new code right now. If a code arrived, use the latest one, or try Resend code in a moment.";
  }
  // The wait may come from the per-minute or per-hour limit (or a reset request), so don't claim a code was sent.
  if (left <= RESEND_SECONDS) return `You can request a new code in ${left}s. If a code arrived, use the latest one.`;
  return `Too many codes were requested for ${email}. If a code arrived, use the latest one, or try again in about ${Math.ceil(left / 60)} minutes.`;
}

export default function VerifyEmailPage() {
  const verifyEmail = useAppStore((s) => s.verifyEmail);
  const resendVerification = useAppStore((s) => s.resendVerification);
  const navigate = useNavigate();
  const location = useLocation() as {
    state?: { email?: string; fromRegister?: boolean; codeSent?: boolean; retryUntil?: number | null };
  };
  const emailFromState = location.state?.email;
  // Register and login (EMAIL_NOT_VERIFIED) both usually just sent a code, but not always
  // (quota, Redis failure), so the copy must not promise a new one.
  const fromRegister = Boolean(location.state?.fromRegister);
  // Set only when /auth/login reported what happened to the code (see LoginPage).
  const { codeSent, retryUntil } = location.state ?? {};
  // Fixed at mount: the notice should not change as the countdown runs.
  const [loginNotice] = useState(() =>
    codeSent === undefined || !emailFromState ? null : loginNoticeFor(emailFromState, codeSent, retryUntil ?? null),
  );

  const [email, setEmail] = useState(emailFromState ?? "");
  const [code, setCode] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isResending, setIsResending] = useState(false);
  // Absolute deadline: derived each tick from the clock, so throttled background timers don't stretch it.
  const [deadline, setDeadline] = useState(() =>
    codeSent === undefined ? (fromRegister ? Date.now() + RESEND_SECONDS * 1000 : 0) : retryUntil ?? 0,
  );
  const [now, setNow] = useState(() => Date.now());
  const cooldown = Math.max(0, Math.ceil((deadline - now) / 1000));
  const [formError, setFormError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  useEffect(() => {
    if (cooldown <= 0) return;
    const t = setTimeout(() => setNow(Date.now()), 1000);
    return () => clearTimeout(t);
  }, [cooldown, now]);

  const startCooldown = () => {
    setNow(Date.now());
    setDeadline(Date.now() + RESEND_SECONDS * 1000);
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setFormError(null);
    setInfo(null);
    if (!email) {
      setFormError("Enter your email address first.");
      return;
    }
    if (code.length !== CODE_LENGTH) {
      setFormError(`Enter the ${CODE_LENGTH}-digit code from your email.`);
      return;
    }
    setIsSubmitting(true);
    try {
      await verifyEmail(email, code);
      navigate("/login", { replace: true });
    } catch (err) {
      setFormError((err as ApiErrorShape).message);
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleResend = async () => {
    setFormError(null);
    setInfo(null);
    if (!email) {
      setFormError("Enter your email address first.");
      return;
    }
    setIsResending(true);
    try {
      await resendVerification(email);
      setInfo("If this address needs verification, a new code is on its way.");
      startCooldown();
    } catch (err) {
      setFormError((err as ApiErrorShape).message);
      // Rate-limited: keep the button off so each click doesn't mint another 429.
      if ((err as ApiErrorShape).status === 429) startCooldown();
    } finally {
      setIsResending(false);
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
          <h1 className="text-2xl font-bold text-text-heading">Verify your email</h1>
          <p className="mt-1 text-sm text-text-secondary">
            {loginNotice
              ? `Enter the ${CODE_LENGTH}-digit code for ${emailFromState}.`
              : fromRegister
              ? `Enter the ${CODE_LENGTH}-digit code for ${emailFromState}. If you didn't get a new code, use the latest one you received or resend.`
              : emailFromState
              ? `Enter the ${CODE_LENGTH}-digit code for ${emailFromState}`
              : `Enter your email and the ${CODE_LENGTH}-digit code we sent you`}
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
          {info && (
            <div
              role="status"
              className="rounded-lg border border-success/30 bg-success/10 px-4 py-3 text-sm text-text-body"
            >
              {info}
            </div>
          )}

          {loginNotice && !info && (
            <p role="status" className="text-sm text-text-secondary">
              {loginNotice}
            </p>
          )}

          {emailFromState && !fromRegister && !info && (
            <p className="text-sm text-text-secondary">
              Your email isn't verified yet. Click Resend code to get a new code.
            </p>
          )}

          {!emailFromState && (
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
                  className="w-full rounded-xl border border-border bg-bg-card py-2.5 pl-10 pr-3 text-sm text-text-body placeholder:text-text-secondary focus:border-accent focus:outline-none"
                  placeholder="example@email.com"
                />
              </div>
            </div>
          )}

          <div>
            <label htmlFor="code" className="mb-1.5 block text-sm font-medium text-text-body">
              Verification Code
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
            Verify Email
          </button>

          <button
            type="button"
            onClick={handleResend}
            disabled={cooldown > 0 || isResending}
            className="flex w-full items-center justify-center gap-2 rounded-xl border border-border py-2.5 text-sm font-medium text-text-body transition hover:bg-bg-card disabled:cursor-not-allowed disabled:opacity-60"
          >
            {isResending && <Loader2 className="h-4 w-4 animate-spin" />}
            {cooldown > RESEND_SECONDS
              ? `Resend code in ${Math.ceil(cooldown / 60)} min`
              : cooldown > 0
              ? `Resend code in ${cooldown}s`
              : "Resend code"}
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
