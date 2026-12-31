import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import * as RadioGroup from "@radix-ui/react-radio-group";
import {
  ArrowLeft,
  Check,
  Eye,
  EyeOff,
  Loader2,
  Pencil,
  Plus,
  Rocket,
  Search,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { api } from "../lib/api";
import type { UserRead } from "../types/api";
import { useAppStore } from "../store/useAppStore";
import ConfirmModal from "../components/ConfirmModal";
import { SidebarToggleButton } from "../components/Sidebar";
import Sidebar from "../components/Sidebar";

const PLANS = [
  {
    id: "free",
    name: "Free",
    price: "Free",
    features: ["30k tokens/day", "1 web search/day"],
  },
  {
    id: "plus",
    name: "Plus",
    emoji: "✨",
    price: "$5.99/mo",
    features: ["60k tokens/day", "5 web searches/day"],
  },
  {
    id: "pro",
    name: "Pro",
    emoji: "🚀",
    price: "$12.99/mo",
    features: ["120k tokens/day", "20 web searches/day"],
  },
];

export default function SettingsPage() {
  const navigate = useNavigate();
  const user = useAppStore((s) => s.user);
  const theme = useAppStore((s) => s.theme);
  const setTheme = useAppStore((s) => s.setTheme);
  const updateProfileDetails = useAppStore((s) => s.updateProfileDetails);
  const deleteAccount = useAppStore((s) => s.deleteAccount);
  const usage = useAppStore((s) => s.usage);
  const isLoadingUsage = useAppStore((s) => s.isLoadingUsage);
  const fetchUsage = useAppStore((s) => s.fetchUsage);

  useEffect(() => {
    fetchUsage();
  }, [fetchUsage]);

  // Determine which card shows as "Active" based on the "plan" field from the backend.
  // If it doesn't match one of the three known plans (e.g. "developer" plan),
  // no card is shown as active.
  const activePlanId = (user?.plan || "").trim().toLowerCase();

  const [details, setDetails] = useState(user?.details || "");
  const [isSavingDetails, setIsSavingDetails] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);

  const [deleteModalOpen, setDeleteModalOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [isDeleting, setIsDeleting] = useState(false);
  const [deleteCode, setDeleteCode] = useState("");
  const [deleteCodeSent, setDeleteCodeSent] = useState(false);
  const [isSendingDeleteCode, setIsSendingDeleteCode] = useState(false);
  const requestAccountCode = useAppStore((s) => s.requestAccountCode);

  const handleSaveDetails = async () => {
    setIsSavingDetails(true);
    setSavedNotice(false);
    try {
      await updateProfileDetails(details);
      setSavedNotice(true);
      setTimeout(() => setSavedNotice(false), 2500);
    } finally {
      setIsSavingDetails(false);
    }
  };

  const handleSendDeleteCode = async () => {
    setIsSendingDeleteCode(true);
    setDeleteError(null);
    try {
      await requestAccountCode("delete");
      setDeleteCodeSent(true);
    } catch (err) {
      setDeleteError((err as { message?: string })?.message || "Could not send the code.");
    } finally {
      setIsSendingDeleteCode(false);
    }
  };

  const handleDeleteAccount = async () => {
    if (!password) {
      setDeleteError("Enter your password to continue.");
      return;
    }
    if (user?.is_twofa_active && deleteCode.length !== 8) {
      setDeleteError("Enter the 8-digit code sent to your email.");
      return;
    }
    setIsDeleting(true);
    setDeleteError(null);
    try {
      await deleteAccount(password, user?.is_twofa_active ? deleteCode : undefined);
      navigate("/login", { replace: true });
    } catch (err) {
      const message = (err as { message?: string })?.message || "Could not delete account.";
      setDeleteError(message);
    } finally {
      setIsDeleting(false);
    }
  };

  return (
    <div className="flex h-screen bg-bg-main">
      <Sidebar />

      <div className="flex min-w-0 flex-1 flex-col overflow-y-auto">
        <header className="flex items-center gap-2 border-b border-border px-4 py-3">
          <SidebarToggleButton />
          <button
            onClick={() => navigate(-1)}
            aria-label="Go back"
            className="flex h-9 w-9 items-center justify-center rounded-xl text-text-body hover:bg-hover"
          >
            <ArrowLeft className="h-4 w-4" />
          </button>
          <h1 className="font-semibold text-text-heading">Settings</h1>
        </header>

        <div className="mx-auto w-full max-w-2xl space-y-8 px-4 py-8">
          {/* Today's Usage */}
          <section>
            <h2 className="mb-1 flex items-center gap-2 text-lg font-semibold text-text-heading">
              Today's Usage <Sparkles className="h-4 w-4 text-accent-light" />
            </h2>
            <p className="mb-4 text-sm text-text-secondary">
              Your daily limit resets at midnight UTC.
            </p>

            {isLoadingUsage && !usage ? (
              <div className="flex items-center gap-2 rounded-2xl border border-border bg-bg-card p-4 text-sm text-text-secondary">
                <Loader2 className="h-4 w-4 animate-spin" />
                Loading usage info...
              </div>
            ) : usage ? (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <UsageMeter
                  icon={<Sparkles className="h-3.5 w-3.5" />}
                  label="Token Usage"
                  used={usage.tokens_used_today}
                  limit={usage.token_limit}
                  formatValue={(n) => n.toLocaleString("en-US")}
                />
                <UsageMeter
                  icon={<Search className="h-3.5 w-3.5" />}
                  label="Web Search"
                  used={usage.searches_used_today}
                  limit={usage.search_limit}
                  formatValue={(n) => n.toLocaleString("en-US")}
                />
              </div>
            ) : (
              <p className="rounded-2xl border border-border bg-bg-card p-4 text-sm text-text-secondary">
                Could not load usage info.
              </p>
            )}
          </section>

          {/* Upgrade Plan */}
          <section>
            <h2 className="mb-1 flex items-center gap-2 text-lg font-semibold text-text-heading">
              Upgrade Your Plan <Rocket className="h-4 w-4 text-accent-light" />
            </h2>
            <p className="mb-4 text-sm text-text-secondary">
              Upgrade for higher limits, more image analysis, and web searches!
            </p>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              {PLANS.map((plan) => {
                const isCurrent = plan.id === activePlanId;
                return (
                  <div
                    key={plan.id}
                    className={`flex flex-col rounded-2xl border p-4 ${
                      isCurrent ? "border-accent bg-accent/5" : "border-border bg-bg-card"
                    }`}
                  >
                    <div className="mb-1 flex items-center gap-1.5 font-semibold text-text-heading">
                      {plan.name} {plan.emoji}
                    </div>
                    <div className="mb-3 text-sm text-text-secondary">{plan.price}</div>
                    <ul className="mb-4 flex-1 space-y-1.5">
                      {plan.features.map((f) => (
                        <li key={f} className="flex items-center gap-1.5 text-xs text-text-body">
                          <Check className="h-3.5 w-3.5 text-success" />
                          {f}
                        </li>
                      ))}
                    </ul>
                    <button
                      disabled={isCurrent}
                      className={`rounded-xl py-2 text-sm font-medium transition ${
                        isCurrent
                          ? "cursor-default bg-bg-sidebar text-text-secondary"
                          : "bg-user-gradient text-white hover:opacity-90"
                      }`}
                    >
                      {isCurrent ? "Active" : "Upgrade"}
                    </button>
                  </div>
                );
              })}
            </div>
          </section>

          {/* Theme */}
          <section>
            <h2 className="mb-3 text-lg font-semibold text-text-heading">Theme</h2>
            <RadioGroup.Root
              value={theme}
              onValueChange={(v) => setTheme(v as "light" | "dark")}
              className="flex flex-wrap gap-3"
              aria-label="Theme selection"
            >
              {[
                { value: "light", label: "Light" },
                { value: "dark", label: "Dark" },
              ].map((opt) => (
                <label
                  key={opt.value}
                  className="flex cursor-pointer items-center gap-2 rounded-xl border border-border bg-bg-card px-4 py-2.5 text-sm text-text-body has-[[data-state=checked]]:border-accent has-[[data-state=checked]]:bg-accent/10"
                >
                  <RadioGroup.Item
                    value={opt.value}
                    className="flex h-4 w-4 items-center justify-center rounded-full border border-border data-[state=checked]:border-accent"
                  >
                    <RadioGroup.Indicator className="h-2 w-2 rounded-full bg-accent" />
                  </RadioGroup.Item>
                  {opt.label}
                </label>
              ))}
            </RadioGroup.Root>
          </section>

          {/* Profile Details */}
          <section>
            <h2 className="mb-3 text-lg font-semibold text-text-heading">Profile Details</h2>
            <p className="mb-2 text-sm text-text-secondary">
              Tell us about yourself so Nova can personalize responses.
            </p>
            <textarea
              value={details}
              onChange={(e) => setDetails(e.target.value)}
              maxLength={4000}
              rows={4}
              placeholder="E.g., I'm a backend developer..."
              className="w-full resize-none rounded-xl border border-border bg-bg-card p-3 text-sm text-text-body placeholder:text-text-secondary focus:border-accent focus:outline-none"
            />
            <div className="mt-3 flex items-center gap-3">
              <button
                onClick={handleSaveDetails}
                disabled={isSavingDetails}
                className="flex items-center gap-2 rounded-xl bg-user-gradient px-4 py-2 text-sm font-semibold text-white transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
              >
                {isSavingDetails && <Loader2 className="h-4 w-4 animate-spin" />}
                Save Details
              </button>
              {savedNotice && (
                <span className="flex items-center gap-1 text-sm text-success">
                  <Check className="h-4 w-4" /> Saved
                </span>
              )}
            </div>

          </section>

          <MemorySection />

          <SecuritySection />

          <section>
            <button
              onClick={() => setDeleteModalOpen(true)}
              className="flex items-center gap-2 rounded-xl border border-danger/30 px-4 py-2 text-sm font-medium text-danger transition hover:bg-danger/10"
            >
              <Trash2 className="h-4 w-4" />
              Permanently Delete Account
            </button>
          </section>
        </div>
      </div>

      <ConfirmModal
        open={deleteModalOpen}
        onOpenChange={(open) => {
          setDeleteModalOpen(open);
          // 2FA may have been switched on in another tab; the store copy can be stale.
          if (open) {
            api.get<UserRead>("/users/me").then((r) => useAppStore.setState({ user: r.data })).catch(() => {});
          }
          if (!open) {
            setPassword("");
            setDeleteCode("");
            setDeleteCodeSent(false);
            setDeleteError(null);
          }
        }}
        title="Delete Account"
        description="Are you sure you want to delete your account? This action cannot be undone."
        confirmLabel="Delete Account"
        danger
        isLoading={isDeleting}
        onConfirm={handleDeleteAccount}
      >
        <div>
          <label htmlFor="delete-password" className="mb-1.5 block text-sm font-medium text-text-body">
            Enter Your Password
          </label>
          <div className="relative">
            <input
              id="delete-password"
              type={showPassword ? "text" : "password"}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full rounded-xl border border-border bg-bg-main py-2 pl-3 pr-10 text-sm text-text-body focus:border-danger focus:outline-none"
              placeholder="••••••••"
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
          {user?.is_twofa_active && (
            <div className="mt-3">
              <label htmlFor="delete-code" className="mb-1.5 block text-sm font-medium text-text-body">
                Email Code
              </label>
              <div className="flex gap-2">
                <input
                  id="delete-code"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  maxLength={8}
                  value={deleteCode}
                  onChange={(e) => setDeleteCode(e.target.value.replace(/\D/g, ""))}
                  className="w-full rounded-xl border border-border bg-bg-main px-3 py-2 text-sm text-text-body focus:border-danger focus:outline-none"
                  placeholder="8-digit code"
                />
                <button
                  type="button"
                  onClick={handleSendDeleteCode}
                  disabled={isSendingDeleteCode}
                  className="shrink-0 rounded-xl border border-border px-3 py-2 text-sm text-text-body hover:bg-hover disabled:opacity-60"
                >
                  {deleteCodeSent ? "Resend code" : "Send code"}
                </button>
              </div>
              {deleteCodeSent && (
                <p className="mt-1.5 text-xs text-text-secondary">Code sent to your email.</p>
              )}
            </div>
          )}
          {deleteError && <p className="mt-1.5 text-xs text-danger">{deleteError}</p>}
        </div>
      </ConfirmModal>
    </div>
  );
}

interface UsageMeterProps {
  icon: React.ReactNode;
  label: string;
  used: number;
  /** null = unlimited (developer plan) */
  limit: number | null;
  formatValue: (n: number) => string;
}

function UsageMeter({ icon, label, used, limit, formatValue }: UsageMeterProps) {
  const isUnlimited = limit === null;
  const pct = isUnlimited ? 0 : Math.min(100, limit > 0 ? (used / limit) * 100 : 100);
  const isNearLimit = !isUnlimited && pct >= 90;

  return (
    <div className="rounded-2xl border border-border bg-bg-card p-4">
      <div className="mb-2 flex items-center gap-1.5 text-sm font-medium text-text-heading">
        {icon}
        {label}
      </div>
      <div className="mb-2 text-lg font-semibold text-text-heading">
        {formatValue(used)}
        <span className="text-sm font-normal text-text-secondary">
          {" "}
          / {isUnlimited ? "unlimited" : formatValue(limit)}
        </span>
      </div>
      {!isUnlimited && (
        <div className="h-1.5 w-full overflow-hidden rounded-full bg-bg-sidebar">
          <div
            className={`h-full rounded-full transition-all ${
              isNearLimit ? "bg-danger" : "bg-user-gradient"
            }`}
            style={{ width: `${pct}%` }}
          />
        </div>
      )}
    </div>
  );
}

const INPUT_CLASS =
  "w-full rounded-xl border border-border bg-bg-card px-3 py-2 text-sm text-text-body placeholder:text-text-secondary focus:border-accent focus:outline-none";
const BUTTON_CLASS =
  "flex items-center gap-2 rounded-xl bg-user-gradient px-4 py-2 text-sm font-semibold text-white transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60";

/** Runs an async action with busy / error / success state for one card. */
function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const inFlight = useRef(false);
  const run = async (fn: () => Promise<void>, success?: string): Promise<boolean> => {
    // Ref guard: `busy` state lags a render, so Enter-key repeats could slip past it.
    if (inFlight.current) return false;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await fn();
      if (success) setNotice(success);
      return true;
    } catch (err) {
      setError((err as { message?: string })?.message || "Something went wrong.");
      return false;
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };
  return { busy, error, notice, run };
}

function Field({
  label,
  value,
  onChange,
  type = "text",
  code,
  autoComplete,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  type?: string;
  code?: boolean;
  autoComplete?: string;
}) {
  return (
    <label className="block text-sm font-medium text-text-body">
      <span className="mb-1.5 block">{label}</span>
      <input
        type={type}
        value={value}
        onChange={(e) => onChange(code ? e.target.value.replace(/\D/g, "") : e.target.value)}
        inputMode={code ? "numeric" : undefined}
        maxLength={code ? 8 : 128}
        autoComplete={code ? "one-time-code" : autoComplete}
        placeholder={code ? "8-digit code" : undefined}
        className={INPUT_CLASS}
      />
    </label>
  );
}

function Status({ error, notice }: { error: string | null; notice: string | null }) {
  if (error) return <p role="alert" className="text-xs text-danger">{error}</p>;
  if (notice) return <p role="status" className="text-xs text-success">{notice}</p>;
  return null;
}

function MemorySection() {
  const on = useAppStore((s) => s.user?.remember_history) !== false;
  const setRememberHistory = useAppStore((s) => s.setRememberHistory);
  const mem = useAction();

  return (
    <section className="space-y-4">
      <h2 className="text-lg font-semibold text-text-heading">Memory</h2>
      <div className="space-y-2 rounded-2xl border border-border bg-bg-card p-4">
        <div className="flex items-center justify-between gap-4">
          <div>
            <p id="memory-label" className="font-medium text-text-heading">Remember past conversations</p>
            <p id="memory-desc" className="text-sm text-text-secondary">
              Let Nova search your earlier chats when your question needs it.
            </p>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={on}
            aria-labelledby="memory-label"
            aria-describedby="memory-desc"
            disabled={mem.busy}
            onClick={() => mem.run(() => setRememberHistory(!on))}
            className={`relative h-6 w-11 shrink-0 rounded-full transition-colors disabled:cursor-not-allowed disabled:opacity-60 ${on ? "bg-accent-dark" : "bg-text-secondary"}`}
          >
            <span
              aria-hidden="true"
              className={`absolute left-0.5 top-0.5 h-5 w-5 rounded-full bg-white transition-transform motion-reduce:transition-none ${on ? "translate-x-5" : ""}`}
            />
          </button>
        </div>
        <Status error={mem.error} notice={null} />
      </div>
      <NovaMemoryCard rememberOn={on} />
    </section>
  );
}

const ICON_BUTTON_CLASS =
  "rounded-lg p-1.5 text-text-secondary transition hover:bg-bg-sidebar hover:text-text-heading disabled:cursor-not-allowed disabled:opacity-60";

function NovaMemoryCard({ rememberOn }: { rememberOn: boolean }) {
  const memories = useAppStore((s) => s.memories);
  const limits = useAppStore((s) => s.memoryLimits);
  const loading = useAppStore((s) => s.isLoadingMemories);
  const fetchMemories = useAppStore((s) => s.fetchMemories);
  const addMemory = useAppStore((s) => s.addMemory);
  const updateMemory = useAppStore((s) => s.updateMemory);
  const deleteMemory = useAppStore((s) => s.deleteMemory);

  const act = useAction();
  const [draft, setDraft] = useState("");
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editText, setEditText] = useState("");
  const [focusId, setFocusId] = useState<string | null>(null);

  useEffect(() => {
    act.run(fetchMemories);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Restore focus after the element it belonged to was removed or swapped.
  useEffect(() => {
    if (!focusId) return;
    document.getElementById(focusId)?.focus();
    setFocusId(null);
  }, [focusId, memories, editingId]);

  const closeEdit = (id: number) => {
    setEditingId(null);
    setFocusId(`memory-edit-btn-${id}`);
  };

  const maxChars = limits?.maxChars;
  const maxItems = limits?.maxItems;
  const full = maxItems !== undefined && memories.length >= maxItems;
  const ready = limits !== null;

  const submitAdd = async () => {
    if (!draft.trim()) return;
    if (await act.run(() => addMemory(draft))) setDraft("");
  };

  const submitEdit = async (id: number) => {
    if (!editText.trim()) return;
    if (await act.run(() => updateMemory(id, editText))) closeEdit(id);
  };

  return (
    <div className="space-y-3 rounded-2xl border border-border bg-bg-card p-4">
      <div className="flex items-center justify-between gap-4">
        <h3 className="font-medium text-text-heading">Nova Memory</h3>
        {ready && (
          <span className="text-sm text-text-secondary">
            {memories.length}/{maxItems}
            <span className="sr-only"> memories used</span>
          </span>
        )}
      </div>
      <p className="text-sm text-text-secondary">Short facts Nova remembers about you. Edit or delete any of them.</p>
      {!rememberOn && (
        <p className="text-sm text-text-secondary">Nova won't use or add memories while this is off.</p>
      )}

      {loading && !ready ? (
        <div className="space-y-2" role="status">
          <span className="sr-only">Loading memories</span>
          {[0, 1, 2].map((i) => (
            <div key={i} className="h-9 animate-pulse rounded-xl bg-bg-sidebar motion-reduce:animate-none" />
          ))}
        </div>
      ) : !ready ? (
        act.error && (
          <button type="button" onClick={() => act.run(fetchMemories)} disabled={act.busy} className={BUTTON_CLASS}>
            Retry
          </button>
        )
      ) : memories.length === 0 ? (
        <p className="text-sm text-text-secondary">No memories yet. Nova will add short facts you share in chat.</p>
      ) : (
        <ul className="space-y-2">
          {memories.map((m) =>
            editingId === m.id ? (
              <li key={m.id} className="space-y-1">
                <div className="flex items-center gap-2">
                  <input
                    autoFocus
                    aria-label="Edit memory"
                    value={editText}
                    maxLength={maxChars}
                    aria-describedby="memory-edit-count"
                    onChange={(e) => setEditText(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") submitEdit(m.id);
                      if (e.key === "Escape" && !act.busy) closeEdit(m.id);
                    }}
                    className={INPUT_CLASS}
                  />
                  <button
                    type="button"
                    aria-label="Save memory"
                    disabled={act.busy || !editText.trim()}
                    onClick={() => submitEdit(m.id)}
                    className={ICON_BUTTON_CLASS}
                  >
                    <Check className="h-4 w-4" />
                  </button>
                  <button
                    type="button"
                    aria-label="Cancel editing"
                    disabled={act.busy}
                    onClick={() => closeEdit(m.id)}
                    className={ICON_BUTTON_CLASS}
                  >
                    <X className="h-4 w-4" />
                  </button>
                </div>
                <p id="memory-edit-count" className="text-xs text-text-secondary">{editText.length}/{maxChars}</p>
              </li>
            ) : (
              <li key={m.id} className="flex items-center gap-2 rounded-xl border border-border px-3 py-1.5">
                <span className="min-w-0 flex-1 break-words text-sm text-text-body">{m.content}</span>
                <button
                  type="button"
                  id={`memory-edit-btn-${m.id}`}
                  aria-label={`Edit memory: ${m.content}`}
                  disabled={act.busy}
                  onClick={() => {
                    setEditingId(m.id);
                    setEditText(m.content);
                  }}
                  className={ICON_BUTTON_CLASS}
                >
                  <Pencil className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  aria-label={`Delete memory: ${m.content}`}
                  disabled={act.busy}
                  onClick={async () => {
                    if (await act.run(() => deleteMemory(m.id))) setFocusId("memory-new");
                  }}
                  className={ICON_BUTTON_CLASS}
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </li>
            ),
          )}
        </ul>
      )}

      {ready && (
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <input
              id="memory-new"
              aria-label="New memory"
              aria-describedby="memory-new-hint"
              value={draft}
              maxLength={maxChars}
              disabled={full}
              placeholder="Add a short fact about you"
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && !full && submitAdd()}
              className={`${INPUT_CLASS} disabled:cursor-not-allowed disabled:opacity-60`}
            />
            <button type="button" onClick={submitAdd} disabled={act.busy || full || !draft.trim()} className={BUTTON_CLASS}>
              {act.busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Plus className="h-4 w-4" />}
              Add
            </button>
          </div>
          {full ? (
            <p id="memory-new-hint" className="text-xs text-text-secondary">Memory is full. Delete a memory to make room.</p>
          ) : (
            <p id="memory-new-hint" className="text-xs text-text-secondary">{draft.length}/{maxChars}</p>
          )}
        </div>
      )}
      <Status error={act.error} notice={null} />
    </div>
  );
}

function SecuritySection() {
  const user = useAppStore((s) => s.user);
  const requestAccountCode = useAppStore((s) => s.requestAccountCode);
  const changePassword = useAppStore((s) => s.changePassword);
  const requestEmailChange = useAppStore((s) => s.requestEmailChange);
  const confirmEmailChange = useAppStore((s) => s.confirmEmailChange);
  const setTwoFactor = useAppStore((s) => s.setTwoFactor);

  const pw = useAction();
  const [pwSent, setPwSent] = useState(false);
  const [curPw, setCurPw] = useState("");
  const [pwCode, setPwCode] = useState("");
  const [newPw, setNewPw] = useState("");

  const em = useAction();
  const [emSent, setEmSent] = useState(false);
  const [newEmail, setNewEmail] = useState("");
  const [emPw, setEmPw] = useState("");
  const [emCode, setEmCode] = useState("");

  const tf = useAction();
  const [tfPw, setTfPw] = useState("");

  const twofaOn = !!user?.is_twofa_active;

  const sendPwCode = async () => {
    if (await pw.run(() => requestAccountCode("password"), "Code sent to your email.")) setPwSent(true);
  };

  const submitPassword = async () => {
    if (newPw.length < 8) return pw.run(async () => { throw { message: "New password must be at least 8 characters." }; });
    const ok = await pw.run(() => changePassword(curPw, pwCode, newPw), "Password changed.");
    if (ok) {
      setPwSent(false);
      setCurPw("");
      setPwCode("");
      setNewPw("");
    }
  };

  const sendEmailCode = async () => {
    if (await em.run(() => requestEmailChange(newEmail.trim(), emPw), "Code sent to the new address.")) {
      setEmSent(true);
    }
  };

  const submitEmail = async () => {
    const ok = await em.run(() => confirmEmailChange(emCode), "Email address updated.");
    if (ok) {
      setEmSent(false);
      setNewEmail("");
      setEmPw("");
      setEmCode("");
    }
  };

  const toggleTwoFactor = async () => {
    const ok = await tf.run(
      () => setTwoFactor(!twofaOn, tfPw),
      twofaOn ? "Two-factor authentication turned off." : "Two-factor authentication turned on.",
    );
    if (ok) setTfPw("");
  };

  return (
    <section className="space-y-4">
      <h2 className="text-lg font-semibold text-text-heading">Security</h2>

      <div className="space-y-3 rounded-2xl border border-border bg-bg-card p-4">
        <h3 className="font-medium text-text-heading">Change Password</h3>
        {!pwSent ? (
          <>
            <p className="text-sm text-text-secondary">
              We'll email a code to {user?.email} to confirm it's you.
            </p>
            <button onClick={sendPwCode} disabled={pw.busy} className={BUTTON_CLASS}>
              {pw.busy && <Loader2 className="h-4 w-4 animate-spin" />}
              Send Code
            </button>
          </>
        ) : (
          <>
            <Field label="Current Password" type="password" value={curPw} onChange={setCurPw} autoComplete="current-password" />
            <Field label="Email Code" code value={pwCode} onChange={setPwCode} />
            <Field label="New Password" type="password" value={newPw} onChange={setNewPw} autoComplete="new-password" />
            <div className="flex gap-2">
              <button onClick={submitPassword} disabled={pw.busy || !curPw || pwCode.length !== 8 || !newPw} className={BUTTON_CLASS}>
                {pw.busy && <Loader2 className="h-4 w-4 animate-spin" />}
                Change Password
              </button>
              <button onClick={sendPwCode} disabled={pw.busy} className="rounded-xl border border-border px-4 py-2 text-sm text-text-body hover:bg-hover disabled:opacity-60">
                Resend Code
              </button>
            </div>
          </>
        )}
        <Status error={pw.error} notice={pw.notice} />
      </div>

      <div className="space-y-3 rounded-2xl border border-border bg-bg-card p-4">
        <h3 className="font-medium text-text-heading">Change Email</h3>
        <p className="text-sm text-text-secondary">Current address: {user?.email}</p>
        {!emSent ? (
          <>
            <Field label="New Email" type="email" value={newEmail} onChange={setNewEmail} autoComplete="email" />
            <Field label="Current Password" type="password" value={emPw} onChange={setEmPw} autoComplete="current-password" />
            <button onClick={sendEmailCode} disabled={em.busy || !newEmail || !emPw} className={BUTTON_CLASS}>
              {em.busy && <Loader2 className="h-4 w-4 animate-spin" />}
              Send Code
            </button>
          </>
        ) : (
          <>
            <p className="text-sm text-text-secondary">Enter the code we sent to {newEmail}.</p>
            <Field label="Email Code" code value={emCode} onChange={setEmCode} />
            <div className="flex gap-2">
              <button onClick={submitEmail} disabled={em.busy || emCode.length !== 8} className={BUTTON_CLASS}>
                {em.busy && <Loader2 className="h-4 w-4 animate-spin" />}
                Confirm Email
              </button>
              <button onClick={sendEmailCode} disabled={em.busy} className="rounded-xl border border-border px-4 py-2 text-sm text-text-body hover:bg-hover disabled:opacity-60">
                Resend Code
              </button>
              <button onClick={() => { setEmSent(false); setEmCode(""); }} disabled={em.busy} className="rounded-xl border border-border px-4 py-2 text-sm text-text-body hover:bg-hover disabled:opacity-60">
                Change address
              </button>
            </div>
          </>
        )}
        <Status error={em.error} notice={em.notice} />
      </div>

      <div className="space-y-3 rounded-2xl border border-border bg-bg-card p-4">
        <h3 className="font-medium text-text-heading">
          Two-Factor Authentication: {twofaOn ? "On" : "Off"}
        </h3>
        <p className="text-sm text-text-secondary">
          {twofaOn
            ? "Signing in and deleting your account require an email code."
            : "Require an email code when you sign in or delete your account."}
        </p>
        <Field label="Current Password" type="password" value={tfPw} onChange={setTfPw} autoComplete="current-password" />
        <button onClick={toggleTwoFactor} disabled={tf.busy || !tfPw} className={BUTTON_CLASS}>
          {tf.busy && <Loader2 className="h-4 w-4 animate-spin" />}
          {twofaOn ? "Turn Off" : "Turn On"}
        </button>
        <Status error={tf.error} notice={tf.notice} />
      </div>
    </section>
  );
}
