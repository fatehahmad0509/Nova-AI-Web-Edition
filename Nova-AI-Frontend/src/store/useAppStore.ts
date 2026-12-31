import { create } from "zustand";
import { api, tokenStorage } from "../lib/api";
import type {
  ApiErrorShape,
  ChatResponse,
  ConversationDetailRead,
  ConversationRead,
  LoginResponse,
  MemoryListRead,
  MemoryRead,
  MessageRead,
  TokenResponse,
  UsageRead,
  UserRead,
} from "../types/api";

type Theme = "light" | "dark";

interface SendMessageArgs {
  message: string;
  conversationId?: string | null;
  imageBase64?: string | null;
  imageMimeType?: string | null;
}

interface AppState {
  // Auth state
  user: UserRead | null;
  isAuthReady: boolean;
  authError: string | null;
  /** true when the backend reports the account as blocked/suspended (HTTP 403). */
  accountSuspended: boolean;

  // Chat state
  conversations: ConversationRead[];
  /** true once conversations have been fetched at least once — lets the sidebar skip a redundant re-fetch on mount. */
  conversationsInitialized: boolean;
  currentConversation: ConversationDetailRead | null;
  isLoadingConversations: boolean;
  isLoadingConversation: boolean;
  /** Set when fetchConversation fails, so the UI can show a retry option instead of staying blank. */
  conversationError: string | null;
  isSending: boolean;
  isAnalyzingImage: boolean;
  /** Set when sendMessage fails (e.g. daily token limit reached), so the UI can show a banner. */
  sendError: string | null;

  // UI state
  sidebarOpen: boolean;
  theme: Theme;

  // Usage state (for the "today's usage" card on the Settings page)
  usage: UsageRead | null;
  isLoadingUsage: boolean;

  // Nova Memory (limits come from the API, never hard-coded)
  memories: MemoryRead[];
  memoryLimits: { maxItems: number; maxChars: number } | null;
  isLoadingMemories: boolean;

  // Actions
  init: () => Promise<void>;
  /** Resolves true when 2FA is required (no session yet), false when signed in. */
  login: (email: string, password: string) => Promise<boolean>;
  verifyTwoFactor: (email: string, code: string) => Promise<void>;
  startSession: (accessToken: string, refreshToken: string) => Promise<void>;
  register: (email: string, password: string) => Promise<void>;
  verifyEmail: (email: string, code: string) => Promise<void>;
  resendVerification: (email: string) => Promise<void>;
  forgotPassword: (email: string) => Promise<void>;
  resetPassword: (email: string, code: string, newPassword: string) => Promise<void>;
  logout: () => Promise<void>;
  fetchConversations: () => Promise<void>;
  fetchConversation: (id: string) => Promise<void>;
  /** Resolves to the conversation id, or null if the user switched conversations meanwhile. */
  sendMessage: (args: SendMessageArgs) => Promise<string | null>;
  deleteConversation: (id: string) => Promise<void>;
  updateProfileDetails: (details: string) => Promise<void>;
  fetchMemories: () => Promise<void>;
  addMemory: (content: string) => Promise<void>;
  updateMemory: (id: number, content: string) => Promise<void>;
  deleteMemory: (id: number) => Promise<void>;
  deleteAccount: (password: string, code: string) => Promise<void>;
  requestAccountCode: (purpose: "password" | "delete") => Promise<void>;
  changePassword: (currentPassword: string, code: string, newPassword: string) => Promise<void>;
  requestEmailChange: (newEmail: string, currentPassword: string) => Promise<void>;
  confirmEmailChange: (code: string) => Promise<void>;
  setTwoFactor: (enabled: boolean, currentPassword: string) => Promise<void>;
  setRememberHistory: (enabled: boolean) => Promise<void>;
  fetchUsage: () => Promise<void>;
  clearCurrentConversation: () => void;
  setSidebarOpen: (open: boolean) => void;
  setTheme: (theme: Theme) => void;
  setAccountSuspended: (suspended: boolean) => void;
  clearSendError: () => void;
}

/** Latest-request-wins guard for fetchConversation; bumped by every fetch and by clearCurrentConversation. */
let conversationRequestId = 0;
/** Latest-send-wins guard so an abandoned send cannot reset isSending of a newer one. */
let sendRequestId = 0;
/** Conversation the user is currently viewing/loading; null on "/" or after clearCurrentConversation. */
let viewConversationId: string | null = null;
/** Conversations with a send still in flight; keeps the lock when the user returns to one. */
const inFlightSends = new Set<string>();

/** Everything tied to a signed-in session; shared by logout, deleteAccount and session expiry. */
export const signedOutState = {
  user: null,
  conversations: [],
  conversationsInitialized: false,
  currentConversation: null,
  memories: [],
  memoryLimits: null,
  usage: null,
} satisfies Partial<AppState>;

export const useAppStore = create<AppState>((set, get) => ({
  user: null,
  isAuthReady: false,
  authError: null,
  accountSuspended: false,

  conversations: [],
  conversationsInitialized: false,
  currentConversation: null,
  isLoadingConversations: false,
  isLoadingConversation: false,
  conversationError: null,
  isSending: false,
  isAnalyzingImage: false,
  sendError: null,

  sidebarOpen: false,
  theme: localStorage.getItem("nova_theme") === "light" ? "light" : "dark",

  usage: null,
  isLoadingUsage: false,

  memories: [],
  memoryLimits: null,
  isLoadingMemories: false,

  init: async () => {
    const token = tokenStorage.getAccess();
    if (!token) {
      set({ isAuthReady: true });
      return;
    }
    // Fire both requests together instead of waiting for /users/me to finish
    // before even starting /chat/conversations — that sequential waterfall
    // (auth check → THEN conversations) was the main reason the sidebar took
    // a few extra seconds to show up on load, not backend/Redis speed.
    const [userResult, conversationsResult] = await Promise.allSettled([
      api.get<UserRead>("/users/me"),
      api.get<ConversationRead[]>("/chat/conversations"),
    ]);

    if (userResult.status === "fulfilled") {
      set({ user: userResult.value.data, isAuthReady: true });
    } else {
      const normalized = userResult.reason as ApiErrorShape;
      // A blocked account keeps its tokens — the response interceptor already
      // triggers the suspension screen for a 403, so don't sign the user out here.
      if (normalized?.error === "ACCOUNT_BLOCKED") {
        set({ isAuthReady: true });
        return;
      }
      tokenStorage.clear();
      set({ user: null, isAuthReady: true });
      return;
    }

    if (conversationsResult.status === "fulfilled") {
      set({ conversations: conversationsResult.value.data, conversationsInitialized: true });
    }
  },

  login: async (email, password) => {
    set({ authError: null });
    try {
      const { data } = await api.post<LoginResponse>("/auth/login", { email, password });
      // 2FA on: no tokens yet, the code screen finishes the sign-in.
      if (data.twofa_required) return true;
      if (!data.access_token || !data.refresh_token) throw new Error("Login response had no tokens.");
      await get().startSession(data.access_token, data.refresh_token);
      return false;
    } catch (err) {
      const normalized = err as ApiErrorShape;
      set({ authError: normalized.message });
      throw normalized;
    }
  },

  verifyTwoFactor: async (email, code) => {
    try {
      const { data } = await api.post<TokenResponse>("/auth/verify-2fa", { email, code });
      await get().startSession(data.access_token, data.refresh_token);
    } catch (err) {
      throw err as ApiErrorShape;
    }
  },

  // Writes tokens and loads the user + conversations (shared by login and 2FA).
  startSession: async (accessToken, refreshToken) => {
    try {
      // A previous session may have ended by expiry (no logout), so drop its memories.
      set({ memories: [], memoryLimits: null });
      tokenStorage.set(accessToken, refreshToken);

      // Same parallelization as init(): fetch the profile and the
      // conversation list together so the sidebar is already populated by
      // the time we navigate into the app, instead of loading it a second
      // time after landing on "/".
      const [userResult, conversationsResult] = await Promise.allSettled([
        api.get<UserRead>("/users/me"),
        api.get<ConversationRead[]>("/chat/conversations"),
      ]);

      if (userResult.status === "fulfilled") {
        set({ user: userResult.value.data });
      } else {
        throw userResult.reason;
      }

      if (conversationsResult.status === "fulfilled") {
        set({ conversations: conversationsResult.value.data, conversationsInitialized: true });
      }
    } catch (err) {
      // `err` here is already the normalized ApiErrorShape produced by the
      // response interceptor (see lib/api.ts) — do NOT run it through
      // normalizeError() again, since it is no longer a raw AxiosError and
      // would just fall back to a generic message.
      const normalized = err as ApiErrorShape;
      set({ authError: normalized.message });
      throw normalized;
    }
  },

  register: async (email, password) => {
    set({ authError: null });
    try {
      await api.post("/auth/register", { email, password });
    } catch (err) {
      const normalized = err as ApiErrorShape;
      set({ authError: normalized.message });
      throw normalized;
    }
  },

  verifyEmail: async (email, code) => {
    await api.post("/auth/verify-email", { email, code });
  },

  resendVerification: async (email) => {
    await api.post("/auth/resend-verification", { email });
  },

  forgotPassword: async (email) => {
    await api.post("/auth/forgot-password", { email });
  },

  resetPassword: async (email, code, newPassword) => {
    await api.post("/auth/reset-password", { email, code, new_password: newPassword });
  },

  logout: async () => {
    const refresh_token = tokenStorage.getRefresh();
    try {
      if (refresh_token) {
        await api.post("/auth/logout", { refresh_token });
      }
    } catch {
      // Ignore network/errors on logout — clear client state regardless.
    } finally {
      tokenStorage.clear();
      set(signedOutState);
    }
  },

  fetchConversations: async () => {
    set({ isLoadingConversations: true });
    try {
      const { data } = await api.get<ConversationRead[]>("/chat/conversations");
      set({ conversations: data, conversationsInitialized: true });
    } finally {
      set({ isLoadingConversations: false });
    }
  },

  fetchConversation: async (id: string) => {
    const token = ++conversationRequestId;
    viewConversationId = id;
    // Leaving the view also drops the "sending" indicator of any request still in flight elsewhere.
    set({
      isLoadingConversation: true,
      currentConversation: null,
      conversationError: null,
      isSending: inFlightSends.has(id),
      isAnalyzingImage: false,
    });
    try {
      const { data } = await api.get<ConversationDetailRead>(`/chat/conversations/${id}`);
      if (token !== conversationRequestId) return;
      set({ currentConversation: data });
    } catch (err) {
      if (token !== conversationRequestId) return;
      const normalized = err as ApiErrorShape;
      set({
        conversationError:
          normalized?.message || "Failed to load conversation. Please try again.",
      });
    } finally {
      if (token === conversationRequestId) set({ isLoadingConversation: false });
    }
  },

  sendMessage: async ({ message, conversationId, imageBase64, imageMimeType }) => {
    set({
      isSending: true,
      isAnalyzingImage: Boolean(imageBase64),
      conversationError: null,
      sendError: null,
    });

    // Optimistically render the user's message immediately.
    const optimisticUserMessage: MessageRead = {
      id: `optimistic-${Date.now()}`,
      role: "user",
      content: message,
      image_base64: imageBase64 ?? null,
      image_mime_type: imageMimeType ?? null,
      created_at: new Date().toISOString(),
    };

    const existing = get().currentConversation;
    set({
      currentConversation: existing
        ? { ...existing, messages: [...existing.messages, optimisticUserMessage] }
        : {
            // Real id when known, so ChatPage's load effect does not refetch and drop this turn.
            id: conversationId ?? "pending",
            title: "New Conversation",
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
            messages: [optimisticUserMessage],
          },
    });

    // "Left" is judged by the conversation being viewed, not by a fetch counter,
    // so the store's own refetches cannot make a live send look abandoned.
    const sentFor = conversationId ?? null;
    if (sentFor) inFlightSends.add(sentFor);
    // A new chat has no id yet, so any fetch/clear since the send (counter bump) means the user left.
    const viewToken = conversationRequestId;
    const hasLeft = () =>
      sentFor === null ? viewToken !== conversationRequestId : viewConversationId !== sentFor;
    const sendToken = ++sendRequestId;

    try {
      const { data } = await api.post<ChatResponse>("/chat", {
        conversation_id: conversationId ?? null,
        message,
        image_base64: imageBase64 ?? null,
        image_mime_type: imageMimeType ?? null,
      });

      if (hasLeft()) {
        // The reply is saved server-side; the user will see it when they open the conversation.
        get().fetchConversations();
        return null;
      }

      // Back on this conversation via a fresh load: that snapshot may lack the reply (or already hold
      // the user message), so merging would duplicate or drop it. Reload instead; this also drops stale GETs.
      if (!get().currentConversation?.messages.some((m) => m.id === optimisticUserMessage.id)) {
        get().fetchConversation(data.conversation_id);
        get().fetchConversations();
        return data.conversation_id;
      }

      set((state) => {
        const base = state.currentConversation;
        const filteredMessages = (base?.messages ?? []).filter(
          (m) => m.id !== optimisticUserMessage.id
        );
        return {
          currentConversation: {
            id: data.conversation_id,
            title: data.title,
            created_at: base?.created_at ?? new Date().toISOString(),
            updated_at: new Date().toISOString(),
            messages: [
              ...filteredMessages,
              data.user_message,
              { ...data.assistant_message, _isNew: true },
            ],
          },
        };
      });

      viewConversationId = data.conversation_id; // a new chat is now the viewed conversation
      // Refresh sidebar conversation list so title/order stays current.
      get().fetchConversations();

      return data.conversation_id;
    } catch (err) {
      // The message was never actually sent — drop the optimistic bubble so
      // the UI doesn't show a user message that the backend never received,
      // and surface an error (e.g. daily token limit reached) so the
      // person knows what happened instead of the request failing silently.
      const normalized = err as ApiErrorShape;
      // User already left: keep the banner (limit errors must surface) but there is no bubble to drop.
      if (hasLeft()) {
        set({ sendError: normalized?.message || "Failed to send message." });
        throw normalized;
      }
      set((state) => {
        const base = state.currentConversation;
        if (!base) return { sendError: normalized?.message || "Failed to send message." };
        const filteredMessages = base.messages.filter((m) => m.id !== optimisticUserMessage.id);
        return {
          currentConversation:
            filteredMessages.length > 0 ? { ...base, messages: filteredMessages } : null,
          sendError: normalized?.message || "Failed to send message.",
        };
      });
      throw normalized;
    } finally {
      if (sentFor) inFlightSends.delete(sentFor);
      // A newer send owns the flags now; don't clear them from under it. On a conversation view the lock is exact.
      if (sendToken === sendRequestId || viewConversationId !== null) {
        set({
          isSending: viewConversationId !== null && inFlightSends.has(viewConversationId),
          isAnalyzingImage: false,
        });
      }
    }
  },

  deleteConversation: async (id: string) => {
    await api.delete(`/chat/conversations/${id}`);
    set((state) => ({
      conversations: state.conversations.filter((c) => c.id !== id),
      currentConversation:
        state.currentConversation?.id === id ? null : state.currentConversation,
    }));
  },

  updateProfileDetails: async (details: string) => {
    const { data } = await api.put<UserRead>("/users/me/details", { details });
    set({ user: data });
  },

  fetchMemories: async () => {
    const uid = get().user?.id;
    set({ isLoadingMemories: true });
    try {
      const { data } = await api.get<MemoryListRead>("/users/me/memories");
      // Ignore a late response if the user logged out or changed meanwhile.
      if (get().user?.id !== uid) return;
      set({ memories: data.items, memoryLimits: { maxItems: data.max_items, maxChars: data.max_chars } });
    } finally {
      set({ isLoadingMemories: false });
    }
  },

  addMemory: async (content: string) => {
    const uid = get().user?.id;
    try {
      const { data } = await api.post<MemoryRead>("/users/me/memories", { content });
      if (get().user?.id !== uid) return; // session changed while the request was in flight
      set((state) => ({ memories: [...state.memories, data] }));
    } catch (err) {
      // 409 may mean the list is full or changed elsewhere: resync the counter.
      if ((err as ApiErrorShape).status === 409) await get().fetchMemories().catch(() => {});
      throw err;
    }
  },

  updateMemory: async (id: number, content: string) => {
    const uid = get().user?.id;
    try {
      const { data } = await api.put<MemoryRead>(`/users/me/memories/${id}`, { content });
      if (get().user?.id !== uid) return;
      set((state) => ({ memories: state.memories.map((m) => (m.id === id ? data : m)) }));
    } catch (err) {
      if ((err as ApiErrorShape).status === 404) await get().fetchMemories().catch(() => {});
      throw err;
    }
  },

  deleteMemory: async (id: number) => {
    try {
      await api.delete(`/users/me/memories/${id}`);
    } catch (err) {
      // Already gone elsewhere: the goal is reached, just drop the stale row.
      if ((err as ApiErrorShape).status !== 404) throw err;
    }
    set((state) => ({ memories: state.memories.filter((m) => m.id !== id) }));
  },

  deleteAccount: async (password: string, code: string) => {
    // Timeout so a hung request cannot keep the delete dialog locked forever.
    await api.delete("/users/me", { data: { password, code }, timeout: 30000 });
    tokenStorage.clear();
    set(signedOutState);
  },

  requestAccountCode: async (purpose) => {
    await api.post("/users/me/code", { purpose });
  },

  // The server invalidates the old tokens; the new pair keeps this session alive.
  changePassword: async (currentPassword, code, newPassword) => {
    const { data } = await api.put<TokenResponse>("/users/me/password", {
      current_password: currentPassword,
      code,
      new_password: newPassword,
    });
    tokenStorage.set(data.access_token, data.refresh_token);
  },

  requestEmailChange: async (newEmail, currentPassword) => {
    await api.post("/users/me/email/request-code", {
      new_email: newEmail,
      current_password: currentPassword,
    });
  },

  confirmEmailChange: async (code) => {
    const { data } = await api.put<UserRead>("/users/me/email", { code });
    set({ user: data });
  },

  setTwoFactor: async (enabled, currentPassword) => {
    const { data } = await api.put<UserRead>("/users/me/2fa", {
      enabled,
      current_password: currentPassword,
    });
    set({ user: data });
  },

  setRememberHistory: async (enabled) => {
    const { data } = await api.put<UserRead>("/users/me/memory", { enabled });
    set({ user: data });
  },

  fetchUsage: async () => {
    set({ isLoadingUsage: true });
    try {
      const { data } = await api.get<UsageRead>("/users/me/usage");
      set({ usage: data });
    } finally {
      set({ isLoadingUsage: false });
    }
  },

  clearCurrentConversation: () => {
    conversationRequestId++; // invalidate any in-flight fetchConversation
    viewConversationId = null;
    set({
      currentConversation: null,
      conversationError: null,
      isLoadingConversation: false,
      isSending: false,
      isAnalyzingImage: false,
    });
  },
  setSidebarOpen: (open) => set({ sidebarOpen: open }),
  setTheme: (theme) => {
    localStorage.setItem("nova_theme", theme);
    set({ theme });
  },
  setAccountSuspended: (suspended) => set({ accountSuspended: suspended }),
  clearSendError: () => set({ sendError: null }),
}));
