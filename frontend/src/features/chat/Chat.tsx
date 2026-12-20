import { Icon } from "../../components/Icon";
import { useCallback, useContext, useEffect, useRef, useState } from "react";
import type { Element as HastElement, Root, RootContent } from "hast";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { ApiError, type Api, type Item } from "../../api/client";
import { txt, list, obj } from "../../lib/format";
import { Feedback } from "../../components/ui";
import { useDraft } from "../../lib/drafts";
import { ComposerAttachments, useChatAttachments } from "./ComposerAttachments";
import { MessageReactions } from "./MessageReactions";
import { Dictation } from "./Dictation";
import { ModelAccounts } from "./ModelAccounts";
import { ApprovalReceipt, ChatApprovals } from "../approvals/ChatApprovals";
import { ChatActions, Commands } from "./Commands";
import { OpenReport, ResearchReport } from "../workflows/ResearchReport";

const markdownPlugins = [remarkGfm];

function citationPlugin(sources: Map<string, string>) {
  const numbers = new Map<string, number>();
  function citation(ref: string): RootContent {
    const id = /^message:([\w-]+)$/.exec(ref)?.[1];
    if (!id || !sources.has(id)) return { type: "text", value: "[Source unavailable]" };
    if (!numbers.has(id)) numbers.set(id, numbers.size + 1);
    return { type: "element", tagName: "button", properties: { "data-source": id },
      children: [{ type: "text", value: `Source ${numbers.get(id)}` }] };
  }

  function expand(node: RootContent, linked = false): RootContent[] {
    if (node.type === "element") {
      if (node.tagName === "pre") return [node];
      if (node.tagName === "code") {
        const child = node.children[0];
        if (!linked && node.children.length === 1 && child?.type === "text" && /^message:[\w-]+$/.test(child.value)) {
          return [citation(child.value)];
        }
        return [node];
      }
      const href = node.properties.href;
      if (!linked && node.tagName === "a" && typeof href === "string" && href.startsWith("message:")) {
        return [citation(href)];
      }
      node.children = node.children.flatMap(child => expand(child, linked || node.tagName === "a")) as HastElement["children"];
    }
    if (node.type !== "text") return [node];
    const parts: RootContent[] = [];
    let offset = 0;
    for (const match of node.value.matchAll(/\uE200([^\uE200\uE201\n]*)\uE201|\bmessage:([\w-]+)/g)) {
      if (match[2] && (linked || !sources.has(match[2]))) continue;
      parts.push({ type: "text", value: node.value.slice(offset, match.index) });
      offset = match.index! + match[0].length;
      if (match[2]) {
        parts.push(citation(match[0]));
        continue;
      }
      const [kind, ...refs] = match[1].split("\uE202");
      for (const ref of new Set(kind === "cite" && refs.length && !linked ? refs : [""])) {
        parts.push(citation(ref));
      }
    }
    parts.push({ type: "text", value: node.value.slice(offset) });
    return parts;
  }
  return () => (tree: Root) => { tree.children = tree.children.flatMap(child => expand(child)); };
}

function ArtifactLink({ href, children }: { href?: string; children?: React.ReactNode }) {
  const open = useContext(OpenReport);
  if (open && href && /^[\w-][\w./%-]*\.(md|html)$/i.test(href) && !href.startsWith("memory/")) {
    try {
      const path = decodeURIComponent(href);
      return <button type="button" className="report-card" onClick={() => open(path)}>{children}</button>;
    } catch { return <>{children}</>; }
  }
  return <a href={href}>{children}</a>;
}
const markdownComponents = { img: ({ alt }: { alt?: string }) => alt || null, a: ArtifactLink };
type MessagePage = { messages: Item[]; hasMore: boolean; nextBefore: string };
const emptyMessagePage: MessagePage = { messages: [], hasMore: false, nextBefore: "" };

function readMessagePage(data: Item): MessagePage {
  const turns = new Map(list(data, "turns").map((turn) => [turn.userMessageId, turn]));
  const messages = list(data, "messages").map((message) => ({ ...message, turn: turns.get(message.id) }));
  return { messages, hasMore: data.hasMore === true, nextBefore: txt(data.nextBefore) };
}

function readTurns(data: Item) {
  const latest = data.latestTurn ? [obj(data.latestTurn)] : [];
  return Array.from(new Map([...list(data, "turns"), ...latest, ...list(data, "activeTurns")]
    .map((turn) => [turn.id, turn])).values());
}

function selectedReply(button: HTMLButtonElement) {
  const body = button.closest(".message-body")?.querySelector(".message-bubble > :is(p, .chat-markdown)");
  const selection = window.getSelection();
  if (!body || !selection || selection.rangeCount !== 1 || selection.isCollapsed ||
      !body.contains(selection.getRangeAt(0).commonAncestorContainer)) return;
  const excerpt = selection.toString().trim();
  selection.removeAllRanges();
  return Array.from(excerpt).slice(0, 1800).join("") || undefined;
}

function readReply(value?: string): { id?: string; excerpt?: string } {
  if (!value?.startsWith("{")) return { id: value };
  try {
    const { id, excerpt } = JSON.parse(value);
    if (typeof id === "string" && typeof excerpt === "string") return { id, excerpt };
  } catch {
    return {};
  }
  return {};
}

function replyQuotes(messages: Item[], messageTurns: Map<unknown, Item>) {
  const sources = new Map<unknown, Item[]>();
  let mostRecentUser: unknown;
  for (const message of messages) {
    if (message.role === "user") {
      mostRecentUser = message.id;
      const turn = messageTurns.get(message.id) ?? obj(message.turn);
      const id = turn.assistantMessageId;
      if (id) sources.set(id, [...(sources.get(id) ?? []), message]);
    } else {
      const group = sources.get(message.id);
      if (group?.length === 1 && group[0].id === mostRecentUser) sources.delete(message.id);
    }
  }
  return sources;
}

function displayTitle(session?: Item) {
  return txt(session?.title) || "Untitled chat";
}

export function Chat({ api, sessionId, messageId, onSelect }: {
  api: Api;
  model: string;
  sessionId?: string;
  messageId?: string;
  onSelect: (id?: string, replace?: boolean, messageId?: string) => void;
}) {
  const shell = useContext(ChatActions);
  const [sessions, setSessions] = useState<Item[]>([]);
  const [modelConfigured, setModelConfigured] = useState(true);
  const modelSetup = useRef<HTMLDialogElement>(null);
  const [modelSetupOpen, setModelSetupOpen] = useState(false);
  const [models, setModels] = useState<Item[]>([]);
  const [defaultModelId, setDefaultModelId] = useState("gpt-6-luna");
  const [modelsError, setModelsError] = useState("");
  const [savingModel, setSavingModel] = useState(false);
  const [modelNotice, setModelNotice] = useState("");
  const [modelsLoading, setModelsLoading] = useState(true);
  const [modelsRevision, setModelsRevision] = useState(0);
  useEffect(() => {
    const openAccounts = () => {
      const [route, search] = window.location.hash.split("?");
      const params = new URLSearchParams(search);
      if (route !== "#/chat" || params.get("connect") !== "models" || !modelSetup.current) return;
      params.delete("connect");
      window.history.replaceState(window.history.state, "", route + (params.size ? "?" + params : ""));
      setModelSetupOpen(true);
      modelSetup.current.showModal();
    };
    openAccounts();
    window.addEventListener("hashchange", openAccounts);
    return () => window.removeEventListener("hashchange", openAccounts);
  }, []);
  const refreshModels = useCallback(() => setModelsRevision(value => value + 1), []);
  const [selected, setSelected] = useState("");
  const [messagePage, setMessagePage] = useState(emptyMessagePage);
  const [archived, setArchived] = useState(false);
  const [revision, setRevision] = useState(0);
  const [loadingSessions, setLoadingSessions] = useState(true);
  const [loadedSelection, setLoadedSelection] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const draft = useDraft(`chat:${selected}`);
  const replyDraft = useDraft(`chat-reply:${selected}`);
  const reply = readReply(replyDraft.value);
  const [replyTarget, setReplyTarget] = useState<Item | null>(null);
  const [finding, setFinding] = useState(false);
  const [messageQuery, setMessageQuery] = useState("");
  const [searchResults, setSearchResults] = useState<Item[] | null>(null);
  const [searchBusy, setSearchBusy] = useState(false);
  const searchVersion = useRef(0);
  const requestDraft = useDraft(`chat-request:${selected}`);
  const modelDraft = useDraft(`chat-model:${selected}`);
  const requestModelDraft = useDraft(`chat-request-model:${selected}`);
  const modelId = modelDraft.value || defaultModelId;
  const selectedModel = models.find((entry) => entry.id === modelId);
  const modelUnavailable = modelsLoading || (modelsError ? Boolean(modelDraft.value && modelDraft.value !== defaultModelId) : !selectedModel || selectedModel.configured !== true);
  const input = draft.value ?? "";
  const [search, setSearch] = useState("");
  const [chatsOpen, setChatsOpen] = useState(false);
  const [copied, setCopied] = useState("");
  const [renaming, setRenaming] = useState(false);
  const [title, setTitle] = useState("");
  const [context, setContext] = useState<Item | null>(null);
  const [turns, setTurns] = useState<Item[]>([]);
  const [refreshMessages, setRefreshMessages] = useState(0);
  const sidebar = useRef<HTMLElement>(null);
  const panel = useRef<HTMLElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const chatSearch = useRef<HTMLInputElement>(null);
  const messageSearch = useRef<HTMLInputElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const [mobile, setMobile] = useState(() => window.matchMedia("(max-width: 760px)").matches);
  const end = useRef<HTMLDivElement>(null);
  const conversation = useRef<HTMLDivElement>(null);
  const composer = useRef<HTMLTextAreaElement>(null);
  const composerFocus = useRef<{ sessionId: string; origin: Element | null } | null>(null);
  const operation = useRef(false);
  const generation = useRef(0);
  const loadedCount = useRef(50);
  const messageRequestVersion = useRef(0);
  const scrollToEnd = useRef(true);
  const { messages, hasMore, nextBefore } = messagePage;
  const attachments = useChatAttachments(api, selected, messagePage);
  const current = sessions.find((session) => session.id === selected);
  const unresolvedTarget = Boolean(messageId && !messages.some((message) => message.id === messageId));
  const readOnly = current?.archived === true;
  const loading = loadingSessions || Boolean(selected && loadedSelection !== selected);
  const disabled = busy || loading || Boolean(selected && (sessionId ?? "legacy") !== selected);
  const messageTurns = new Map(turns.map((turn) => [turn.userMessageId, turn]));
  const responseTurns = new Map<unknown, Item>();
  for (const turn of turns) {
    if (turn.assistantMessageId && !responseTurns.has(turn.assistantMessageId)) responseTurns.set(turn.assistantMessageId, turn);
  }
  const quotes = replyQuotes(messages, messageTurns);
  const runningTurn = turns.find((turn) => turn.status === "running");
  const queuedCount = turns.filter((turn) => turn.status === "queued").length;
  const preparingReply = Boolean(runningTurn || queuedCount);
  const editDraft = (value?: string) => {
    draft.write(value || undefined);
    requestDraft.write();
    requestModelDraft.write();
  };

  useEffect(() => {
    let stale = false;
    setModelsLoading(true);
    setModelsError("");
    api("/models").then((data) => {
      if (stale) return;
      const available = list(data, "models").filter((entry) => typeof entry.id === "string" && typeof entry.label === "string");
      if (!available.length || typeof data.defaultModelId !== "string") throw new Error("Model list is unavailable.");
      setModels(available);
      setDefaultModelId(data.defaultModelId);
    }).catch(() => {
      if (!stale) { setModels([]); setModelsError("Could not load models. Retry to load other models."); }
    }).finally(() => { if (!stale) setModelsLoading(false); });
    return () => { stale = true; };
  }, [api, modelsRevision]);

  useEffect(() => {
    if (!requestDraft.value || loadedSelection !== selected) return;
    if (turns.some((turn) => turn.id === requestDraft.value && turn.sessionId === selected)
        || messages.some((message) => message.role === "user" && message.runId === requestDraft.value)) {
      editDraft();
      replyDraft.write();
      attachments.clear();
    }
  }, [loadedSelection, selected, turns, messages, requestDraft.value]);

  useEffect(() => {
    const version = ++generation.current;
    operation.current = false;
    setBusy(false);
    return () => { if (generation.current === version) generation.current++; };
  }, [api, selected]);

  useEffect(() => {
    let stale = false;
    setLoadingSessions(true);
    setError("");
    Promise.all([api("/chat-sessions"), api("/chat-sessions?archived=true")])
      .then(([data, archiveData]) => {
        if (stale) return;
        const available = [...list(data, "sessions"), ...list(archiveData, "sessions")];
        setSessions(available);
        setModelConfigured(data.modelConfigured !== false);
        const preferred = sessionId ?? "legacy";
        const session = available.find((item) => item.id === preferred);
        setSelected(session ? preferred : "");
        if (session) setArchived(session.archived === true);
        else setError("This conversation is no longer available. Choose another chat.");
      })
      .catch((reason: unknown) => { if (!stale) setError(reason instanceof Error ? reason.message : String(reason)); })
      .finally(() => { if (!stale) setLoadingSessions(false); });
    return () => { stale = true; };
  }, [api, revision, sessionId]);

  useEffect(() => {
    setMessagePage(emptyMessagePage);
    setContext(null);
    setTurns([]);
    setRenaming(false);
    setCopied("");
    setLoadedSelection("");
    composerFocus.current = null;
    if (!selected) return;
    scrollToEnd.current = true;
    loadedCount.current = 50;
    setSearchBusy(false);
    setFinding(false);
    setMessageQuery("");
    setSearchResults(null);
    searchVersion.current++;
  }, [api, selected]);

  useEffect(() => {
    if (!selected) return;
    let stale = false;
    let timer: ReturnType<typeof setTimeout>;
    let tracking = false;
    let pending = false;
    const load = async () => {
      if (pending || document.visibilityState === "hidden") return;
      pending = true;
      clearTimeout(timer);
      const version = messageRequestVersion.current;
      const currentRequest = () => !stale && version === messageRequestVersion.current;
      try {
        const data = await api(`/chat-sessions/${encodeURIComponent(selected)}/messages${messageId ? `?around=${encodeURIComponent(messageId)}` : ""}`);
        if (!currentRequest()) return;
        const freshTurns = readTurns(data);
        setTurns(freshTurns);
        const latestContext = freshTurns.reduce<Item | null>((latest, turn) =>
          turn.context && (!latest || Number(turn.createdAt) >= Number(latest.createdAt)) ? turn : latest, null)?.context;
        setContext(latestContext ? obj(latestContext) : null);
        let page = readMessagePage(data);
        if (!messageId) {
          while (page.hasMore && page.messages.length < Math.min(loadedCount.current, 1000)) {
            const olderPage = readMessagePage(await api(`/chat-sessions/${encodeURIComponent(selected)}/messages?before=${encodeURIComponent(page.nextBefore)}`));
            if (!currentRequest()) return;
            page = { ...olderPage, messages: [...olderPage.messages, ...page.messages] };
          }
        }
        setMessagePage(page);
        const session = obj(data.session);
        setSessions((previous) => previous.map((item) => item.id === session.id ? session : item));
        tracking = freshTurns.some((turn) => turn.status === "queued" || turn.status === "running");
      } catch (reason) {
        if (currentRequest()) {
          if (messageId) setMessagePage(emptyMessagePage);
          setError(reason instanceof Error ? reason.message : String(reason));
          tracking = true;
        }
      } finally {
        if (currentRequest()) {
          setLoadedSelection(selected);
          pending = false;
          timer = setTimeout(() => void load(), tracking ? 700 : 2500);
        }
      }
    };
    const wake = () => { if (document.visibilityState !== "hidden") void load(); };
    window.addEventListener("focus", wake);
    document.addEventListener("visibilitychange", wake);
    void load();
    return () => { stale = true; clearTimeout(timer); window.removeEventListener("focus", wake); document.removeEventListener("visibilitychange", wake); };
  }, [api, selected, messageId, refreshMessages]);

  useEffect(() => {
    if (!messageId && scrollToEnd.current) end.current?.scrollIntoView({ block: "end", behavior: "smooth" });
  }, [messages.length, busy, messageId]);

  useEffect(() => {
    const request = composerFocus.current;
    if (disabled || request?.sessionId !== selected) return;
    composerFocus.current = null;
    if (document.activeElement === document.body || document.activeElement === request.origin) composer.current?.focus();
  }, [disabled, selected]);

  useEffect(() => {
    let stale = false;
    if (!reply.id) setReplyTarget(null);
    if (reply.id && selected) {
      api(`/chat-sessions/${encodeURIComponent(selected)}/messages/${encodeURIComponent(reply.id)}`)
        .then((target) => { if (!stale) setReplyTarget(target); })
        .catch((cause: unknown) => {
          if (stale) return;
          setReplyTarget(null);
          if (cause instanceof ApiError && (cause.status === 400 || cause.status === 404)) replyDraft.write();
        });
    }
    return () => { stale = true; };
  }, [api, selected, reply.id, refreshMessages, messagePage]);

  useEffect(() => { setMessagePage(emptyMessagePage); }, [messageId]);

  useEffect(() => {
    if (!messageId || loadedSelection !== selected) return;
    const target = Array.from(conversation.current?.querySelectorAll<HTMLElement>("article") ?? []).find((element) => element.dataset.messageId === messageId);
    target?.scrollIntoView({ block: "center" });
    target?.focus({ preventScroll: true });
    scrollToEnd.current = false;
  }, [messageId, loadedSelection, messages.length]);

  useEffect(() => {
    const query = window.matchMedia("(max-width: 760px)");
    const change = () => { setMobile(query.matches); if (!query.matches) setChatsOpen(false); };
    query.addEventListener("change", change);
    return () => query.removeEventListener("change", change);
  }, []);

  useEffect(() => {
    if (!mobile || !chatsOpen || !sidebar.current) return;
    const inertElements: HTMLElement[] = [];
    let ancestor: HTMLElement = sidebar.current;
    while (ancestor.parentElement) {
      for (const sibling of Array.from(ancestor.parentElement.children)) {
        if (sibling !== ancestor && sibling instanceof HTMLElement && !sibling.inert) {
          sibling.inert = true;
          inertElements.push(sibling);
        }
      }
      ancestor = ancestor.parentElement;
    }
    chatSearch.current?.focus();
    const key = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); setChatsOpen(false); }
      if (event.key === "Tab") {
        const controls = Array.from(sidebar.current?.querySelectorAll<HTMLElement>("button:not(:disabled),input:not(:disabled),select:not(:disabled)") ?? [])
          .filter((element) => element.getClientRects().length > 0 && !element.closest(".visually-hidden"));
        const first = controls[0], last = controls[controls.length - 1];
        if (event.shiftKey && (document.activeElement === first || !sidebar.current?.contains(document.activeElement))) { event.preventDefault(); last?.focus(); }
        else if (!event.shiftKey && (document.activeElement === last || !sidebar.current?.contains(document.activeElement))) { event.preventDefault(); first?.focus(); }
      }
    };
    document.addEventListener("keydown", key);
    return () => { inertElements.forEach((element) => { element.inert = false; }); document.removeEventListener("keydown", key); trigger.current?.focus(); };
  }, [mobile, chatsOpen]);

  const refresh = () => {
    messageRequestVersion.current++;
    setRefreshMessages((value) => value + 1);
  };

  const run = async (work: (valid: () => boolean) => Promise<void>) => {
    if (operation.current || disabled) return;
    operation.current = true;
    const version = generation.current;
    const valid = () => generation.current === version;
    setBusy(true);
    setError("");
    try { await work(valid); }
    catch (reason) { if (valid()) setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { if (valid()) { operation.current = false; setBusy(false); } }
  };
  const send = () => {
    const message = input.trim() || (attachments.ids.length ? "Please review the attached files." : "");
    if (modelUnavailable || !message || !attachments.ready || !selected || readOnly || unresolvedTarget || (reply.id && replyTarget?.id !== reply.id)) return;
    void run(async (valid) => {
      composerFocus.current = { sessionId: selected, origin: document.activeElement };
      const requestId = requestDraft.value ?? crypto.randomUUID();
      requestDraft.write(requestId);
      const requestModelId = (requestDraft.value && requestModelDraft.value) || modelId;
      requestModelDraft.write(requestModelId);
      let accepted: Item;
      try {
        accepted = await api("/chat-turns", { message, sessionId: selected, requestId, modelId: requestModelId, attachmentIds: attachments.ids, ...(reply.id ? { replyToMessageId: reply.id, replyExcerpt: reply.excerpt } : {}) });
        if (accepted.id !== requestId || accepted.sessionId !== selected) throw new Error("Unexpected reply from the workspace.");
      } catch (error) {
        if (!valid()) return;
        if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
          requestDraft.write();
          requestModelDraft.write();
          throw error;
        }
        const recovered = await api(`/chat-turns/${encodeURIComponent(requestId)}`).catch(() => null);
        if (!valid()) return;
        if (recovered?.id !== requestId || recovered.sessionId !== selected) {
          throw new Error("Could not confirm whether your message was sent. Send again to check the same request.");
        }
        accepted = recovered;
      }
      if (!valid()) return;
      editDraft();
      replyDraft.write();
      attachments.clear();
      scrollToEnd.current = true;
      setTurns((previous) => [...previous.filter((turn) => turn.id !== accepted.id), accepted]);
      refresh();
    });
  };
  const cancelTurn = (turn: Item) => void run(async (valid) => {
    try {
      const cancelled = await api(`/chat-turns/${encodeURIComponent(txt(turn.id))}/cancel`, { expectedStatus: turn.status });
      if (!valid()) return;
      setTurns((previous) => previous.map((item) => item.id === cancelled.id ? cancelled : item));
      refresh();
    } catch (error) {
      if (valid() && error instanceof ApiError && error.status === 409) refresh();
      throw error;
    }
  });
  const newChat = () => void run(async (valid) => {
    const session = await api("/chat-sessions", {});
    if (!valid()) return;
    setSessions((previous) => [session, ...previous]);
    setSelected(txt(session.id));
    onSelect(txt(session.id));
    setArchived(false);
    setSearch("");
    setChatsOpen(false);
    setRevision((value) => value + 1);
  });
  const updateSession = (changes: Item) => void run(async (valid) => {
    const session = await api(`/chat-sessions/${encodeURIComponent(selected)}`, changes, "PATCH");
    if (!valid()) return;
    setSessions((previous) => previous.map((item) => item.id === session.id ? session : item));
    setRenaming(false);
    if (changes.archived === true) {
      const fallback = sessions.find((item) => item.id !== selected && item.archived !== true);
      onSelect(fallback?.id === "legacy" ? undefined : txt(fallback?.id) || txt(session.id), true);
    } else if (changes.archived === false) {
      setArchived(false);
      onSelect(selected === "legacy" ? undefined : selected, true);
    }
    setRevision((value) => value + 1);
  });
  const older = () => void run(async (valid) => {
    const element = conversation.current;
    const height = element?.scrollHeight ?? 0;
    const top = element?.scrollTop ?? 0;
    const page = readMessagePage(await api(`/chat-sessions/${encodeURIComponent(selected)}/messages?before=${encodeURIComponent(nextBefore)}`));
    if (!valid()) return;
    scrollToEnd.current = false;
    setMessagePage((previous) => { const combined = [...page.messages, ...previous.messages]; loadedCount.current = combined.length; return { ...page, messages: combined }; });
    requestAnimationFrame(() => { if (valid() && element) element.scrollTop = top + element.scrollHeight - height; });
  });
  const filteredSessions = sessions.filter((session) => (session.archived === true) === archived && `${displayTitle(session)} ${session.id === "legacy" ? "Main chat" : ""}`.toLocaleLowerCase().includes(search.toLocaleLowerCase().trim()));
  const mainChat = filteredSessions.find((session) => session.id === "legacy");
  const sideChats = filteredSessions.filter((session) => session.id !== "legacy");
  const openSession = (id: string) => {
    setError("");
    setSelected(id);
    onSelect(id === "legacy" ? undefined : id);
    setChatsOpen(false);
  };
  const copyMessage = async (message: Item, index: number) => {
    try {
      await navigator.clipboard.writeText(txt(message.content ?? message.text));
      setCopied(txt(message.id) || String(index));
    } catch { setError("Couldn't copy this message. Select its text and copy it manually."); }
  };
  const sessionButton = (session: Item, main = false) => (
    <button type="button" key={txt(session.id)} className={`session-link ${session.id === selected ? "active" : ""}`}
      aria-label={main ? `${displayTitle(session)}${displayTitle(session) === "Main chat" ? "" : " (Main chat)"}` : `Open chat ${displayTitle(session)} (${txt(session.id)})`}
      aria-current={session.id === selected ? "page" : undefined} disabled={disabled} onClick={() => openSession(txt(session.id))}>
      <span className="session-icon" aria-hidden="true">{main ? "◉" : "◇"}</span>
      <span className="session-text"><strong>{displayTitle(session)}</strong><small>{Number(session.messageCount) || 0} messages</small></span>
    </button>
  );

  return (
    <div className={`chat-workspace ${chatsOpen ? "sidebar-open" : ""}`}>
      <aside ref={sidebar} role={mobile && chatsOpen ? "dialog" : undefined} aria-modal={mobile && chatsOpen ? true : undefined} className="conversation-sidebar" aria-label="Your conversations">
        <div className="conversation-sidebar-heading"><span>Conversations</span><button className="conversation-sidebar-close" type="button" aria-label="Close chats" onClick={() => setChatsOpen(false)}>×</button></div>
        <label className="chat-search"><span aria-hidden="true">⌕</span><input ref={chatSearch} aria-label="Search chats" title="Filter conversation titles" placeholder="Search chats" value={search} disabled={disabled} onChange={(event) => setSearch(event.target.value)} /></label>
        <label className="visually-hidden">Choose chat
          <select aria-label="Choose chat" value={selected} disabled={disabled || !sessions.length} onChange={(event) => openSession(event.target.value)}>
            {!sessions.length && <option value="">{archived ? "No archived chats" : "No chats yet"}</option>}
            {sessions.map((session) => <option key={txt(session.id)} value={txt(session.id)}>{displayTitle(session)} ({Number(session.messageCount) || 0})</option>)}
          </select>
        </label>
        <div className="conversation-list">
          {mainChat && sessionButton(mainChat, true)}
          <div className="conversation-list-heading"><span>{archived ? "Archived chats" : "Side chats"}</span><span>{sideChats.length}</span></div>
          {sideChats.map((session) => sessionButton(session))}
          {!filteredSessions.length && !loading && <p className="no-conversations">{search ? "No matching chats" : archived ? "No archived chats" : "No chats yet"}</p>}
          <button className="new-chat-button" type="button" disabled={disabled} onClick={newChat}><span aria-hidden="true">＋</span> New chat</button>
        </div>
        <button className="archive-toggle" type="button" disabled={disabled} onClick={() => { setArchived(!archived); setRenaming(false); setSearch(""); const first = sessions.find((item) => (item.archived === true) !== archived); if (first) openSession(txt(first.id)); }}><span aria-hidden="true">▤</span> {archived ? "Show active chats" : "Show archived chats"}</button>
      </aside>
      <section ref={panel} className="chat-panel">
        <div className="chat-topline">
          <button ref={trigger} className="chat-sidebar-toggle" type="button" aria-expanded={chatsOpen} disabled={disabled} onClick={() => setChatsOpen(!chatsOpen)}>{chatsOpen ? "Hide chats" : "Show chats"}</button>
          <div className="chat-title"><span className="chat-title-symbol" aria-hidden="true">✳</span><div><h2 ref={heading} tabIndex={-1}>{current ? displayTitle(current) : "Conversation unavailable"}</h2><span>{readOnly ? "Archived conversation" : "Your personal workspace"}</span></div></div>
          <div className="chat-controls">
            <button type="button" disabled={disabled || !current} onClick={() => { setTitle(txt(current?.title)); setRenaming(true); }}>Rename chat</button>
            <button type="button" disabled={disabled || !current || preparingReply} onClick={() => updateSession({ archived: !readOnly })}>{readOnly ? "Restore chat" : "Archive chat"}</button>
          </div>
        </div>
        <Feedback loading={loading} error={error} notice={!modelConfigured && !selectedModel?.configured && !modelsLoading ? "Connect a model from the model menu to send messages." : undefined} />
        {draft.warning && <Feedback notice={draft.warning} />}
        {renaming && <form className="chat-rename" onSubmit={(event) => { event.preventDefault(); if (title.trim()) updateSession({ title: title.trim() }); }}>
          <label className="native-field">Chat title<input aria-label="Chat title" maxLength={100} value={title} disabled={disabled} onChange={(event) => setTitle(event.target.value)} autoFocus /></label>
          <button type="submit" disabled={disabled || !title.trim()}>Save title</button>
          <button type="button" disabled={disabled} onClick={() => setRenaming(false)}>Cancel</button>
        </form>}
        {current && finding && <form className="chat-message-search" onKeyDown={event => {
          if (event.key === "Escape") { setFinding(false); composer.current?.focus(); }
        }} onSubmit={(event) => {
          event.preventDefault();
          if (!messageQuery.trim() || searchBusy) return;
          const version = ++searchVersion.current;
          setSearchBusy(true);
          api(`/chat-sessions/${encodeURIComponent(selected)}/search?q=${encodeURIComponent(messageQuery.trim())}`)
            .then((data) => { if (version === searchVersion.current) setSearchResults(list(data, "results")); })
            .catch((cause: unknown) => { if (version === searchVersion.current) setError(cause instanceof Error ? cause.message : String(cause)); })
            .finally(() => { if (version === searchVersion.current) setSearchBusy(false); });
        }}><label><input autoFocus placeholder="Search messages" ref={messageSearch} aria-label="Search in this chat" value={messageQuery} maxLength={1000} onChange={(event) => setMessageQuery(event.target.value)} /></label><button disabled={searchBusy || !messageQuery.trim()}>Search</button><button type="button" onClick={() => { setFinding(false); composer.current?.focus(); }}>Close search</button></form>}
        {finding && searchResults && <div className="chat-search-results" aria-label="Message search results"><p>{searchResults.length} matching messages</p>{searchResults.map((result) => <button type="button" key={txt(result.id)} onClick={() => { setFinding(false); onSelect(selected === "legacy" ? undefined : selected, false, txt(result.id)); }}>{txt(result.role)}: {txt(result.excerpt)}</button>)}</div>}
        {messageId && <button type="button" onClick={() => onSelect(selected === "legacy" ? undefined : selected)}>Return to latest messages</button>}
        <div className="conversation" ref={conversation} onScroll={() => { const element = conversation.current; if (element) scrollToEnd.current = element.scrollHeight - element.scrollTop - element.clientHeight < 80; }} role="log" aria-label="Conversation" aria-live="polite">
          <div className="conversation-inner">
            {hasMore && messages.length < 1000 && <button type="button" className="load-older" disabled={disabled || preparingReply} onClick={older}>Load older messages</button>}
            {hasMore && messages.length >= 1000 && <p>Use Search in this chat to open earlier messages.</p>}
            {!messages.length && !loading ? <div className="chat-empty">
              <span aria-hidden="true">✳</span><h3>{readOnly ? "Archived conversation" : "What are we working on?"}</h3>
              <p>{readOnly ? "Restore this chat to continue the conversation." : "Bring an idea, a question, or a task. Let's make progress."}</p>
              {!readOnly && current && <div className="chat-suggestions">{["Help me plan my week", "What do you remember about me?", "Help me break down a goal"].map((prompt) => <button key={prompt} disabled={disabled || !selected} onClick={() => editDraft(prompt)}>{prompt}</button>)}</div>}
            </div> : messages.map((message, index) => {
              const turn = messageTurns.get(message.id) ?? obj(message.turn);
              const response = responseTurns.get(message.id);
              const requested = txt(response?.modelId).replace(/^litellm:(account\/)?/, "");
              const reported = txt(obj(response?.context).reportedModel);
              const group = quotes.get(message.id);
              const sources = new Map(list(message, "citations").map(source => [txt(source.id), txt(source.sessionId)]));
              const explicitReply = obj(turn.replyTo);
              return <article className={`message ${message.role === "user" ? "user-message" : "assistant-message"}`} key={txt(message.id) || index} data-message-id={txt(message.id)} tabIndex={-1} data-highlighted={message.id === messageId || undefined}>
                <span className="message-avatar">{message.role === "user" ? "Y" : "✳"}</span>
                <div className="message-body"><div className="message-author">{message.role === "user" ? "You" : "Assistant"}</div>
                  <div className="message-bubble">
                    {turn.replyToMessageId ? <button type="button" className="chat-reply-quote" disabled={!explicitReply.id} onClick={() => onSelect(selected === "legacy" ? undefined : selected, false, txt(explicitReply.id))}>{explicitReply.id ? `Reply to ${txt(explicitReply.content).slice(0, 96)}` : "Reply target no longer available"}</button> : null}
                    {group?.map(source => {
                      const excerpt = txt(source.content ?? source.text).trim().replace(/\s+/g, " ");
                      return <button type="button" key={txt(source.id)} className="chat-reply-quote"
                        onClick={() => onSelect(selected === "legacy" ? undefined : selected, false, txt(source.id))}>
                        Reply to <q>{excerpt.length > 96 ? excerpt.slice(0, 95) + "…" : excerpt}</q>
                      </button>;
                    })}
                    {message.role === "user" ? <p>{txt(message.content ?? message.text)}</p> :
                      <div className="chat-markdown"><Markdown remarkPlugins={markdownPlugins} rehypePlugins={[citationPlugin(sources)]} components={{
                        ...markdownComponents,
                        button: ({ node, children }) => {
                          const id = txt(node?.properties["data-source"]);
                          const session = sources.get(id);
                          return session ? <button type="button" className="chat-citation" onClick={() => onSelect(session === "legacy" ? undefined : session, false, id)}>{children}</button> : null;
                        },
                      }} skipHtml>{txt(message.content ?? message.text)}</Markdown></div>}
                  </div>
                  {list(message, "approvals").map(item => <ApprovalReceipt key={txt(item.id)} api={api} item={item} />)}
                  {Boolean(message.research) && <ResearchReport api={api} research={obj(message.research)} />}
                  {list(turn, "attachments").length > 0 && <ul className="message-attachments" aria-label="Message attachments">{list(turn, "attachments").map((attachment) => <li key={txt(attachment.id)}>{attachment.unavailable ? "Attachment no longer available" : `${txt(attachment.name)} (${Number(attachment.size)} bytes)`}</li>)}</ul>}
                  {turn.status === "running" && <div className="message-turn-status">In progress</div>}
                  {turn?.status === "queued" && <div className="message-turn-status">
                    <span>Queued</span>
                    <button type="button" aria-label={`Remove queued message ${index + 1}`} disabled={disabled} onClick={() => cancelTurn(turn)}>Remove</button>
                  </div>}
                  {turn?.error ? <p className="task-error" role="status">{txt(turn.error)}
                    {shell && txt(turn.error).startsWith("Local daily token budget exceeded.") && (
                      <> <button type="button" onClick={shell.settings}>View workspace usage</button></>
                    )}
                  </p> : null}
                    {requested && txt(response?.modelId).startsWith("litellm:") && !message.research && <details className="message-model">
                      <summary>{reported || "Requested " + requested}</summary>
                      <div>Requested {requested}</div>
                      <div>{reported ? "Gateway reported " + reported : "Response model unavailable"}</div>
                    </details>}
                  <div className="chat-message-actions" role="group" aria-label="Message actions">
                    {!readOnly && <button type="button" aria-label={`Reply to ${message.role === "user" ? "your" : "assistant"} message ${index + 1}`} disabled={disabled} onMouseDown={event => event.preventDefault()}
                      onClick={event => {
                        const excerpt = selectedReply(event.currentTarget);
                        const id = txt(message.id);
                        replyDraft.write(excerpt ? JSON.stringify({ id, excerpt }) : id);
                        requestDraft.write();
                        composer.current?.focus();
                      }}><Icon name="reply" size={15}/>Reply</button>}
                    <button className="message-copy" type="button" aria-label={`Copy ${message.role === "user" ? "your" : "assistant"} message ${index + 1}`} disabled={disabled} onClick={() => void copyMessage(message, index)}><Icon name="copy" size={15}/>{copied === (txt(message.id) || String(index)) ? "Copied" : "Copy"}</button>
                    {message.id ? <MessageReactions api={api} sessionId={selected} message={message} readOnly={readOnly} onChange={(reactions) => {
                      setMessagePage((previous) => ({ ...previous, messages: previous.messages.map((item) =>
                        item.id === message.id ? { ...item, reactions } : item) }));
                      refresh();
                    }} /> : null}
                  </div>
                </div>
              </article>;
            })}
            {preparingReply && <div className="thinking" role="status">
              <span aria-hidden="true">✳</span>{runningTurn ? " Working on it." : ""}
              {queuedCount ? ` ${queuedCount} message${queuedCount === 1 ? "" : "s"} queued.` : ""}
            </div>}
            <div ref={end} />
          </div>
        </div>
        <div className="composer-dock">
          <ChatApprovals api={api} onChange={refresh} />
          <form className="composer" onSubmit={(event) => { event.preventDefault(); send(); }}>
            {reply.id && <div className="composer-reply" role="status"><span>{replyTarget?.id === reply.id ? `Replying to ${txt(replyTarget.role)}: ${reply.excerpt ? reply.excerpt.slice(0, 160) + (reply.excerpt.length > 160 ? "…" : "") : txt(replyTarget.content).slice(0, 160)}` : "Checking reply target…"}</span><button type="button" onClick={() => { replyDraft.write(); requestDraft.write(); composer.current?.focus(); }}>Dismiss quote</button></div>}
            <label htmlFor="message" className="visually-hidden">Message your assistant</label>
            <textarea id="message" ref={composer} value={input} onChange={(event) => editDraft(event.target.value)} disabled={disabled || !selected || readOnly || unresolvedTarget} rows={2} maxLength={12000} placeholder={readOnly ? "Restore this chat to continue." : "Ask anything, or describe a task…"} onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); send(); } }} />
            <div className="composer-footer">
              <ComposerAttachments api={api} sessionId={selected} disabled={disabled || !selected || readOnly} attachments={attachments} onEdit={() => requestDraft.write()} />
              <Commands disabled={disabled} focus={() => composer.current?.focus()}
                findChat={() => mobile ? setChatsOpen(true) : chatSearch.current?.focus()}
                findMessage={() => { setFinding(true); messageSearch.current?.focus(); }} />
              <label className="composer-model-picker"><span className="visually-hidden">Model for this chat</span><select title="Also sets the default for new chats and background jobs" aria-label="Model for this chat" aria-describedby="chat-model-status" value={modelId} disabled={disabled || !selected || readOnly || modelsLoading || savingModel || Boolean(requestDraft.value)} onChange={(event) => {
                if (event.target.value === "setup") { setModelSetupOpen(true); modelSetup.current?.showModal(); }
                else {
                  const next = event.target.value;
                  modelDraft.write(next);
                  setSavingModel(true);
                  setModelNotice("");
                  void api("/models/default", { modelId: next }, "PUT").then(() => {
                    setDefaultModelId(next);
                  }).catch(() => {
                    setModelNotice("Only this chat changed. Could not save the default for new jobs.");
                  }).finally(() => setSavingModel(false));
                }
              }}>
                {!selectedModel && <option value={modelId}>{modelId === "gpt-6-luna" ? "GPT-6 Luna" : modelId}{modelId !== defaultModelId ? " · unavailable" : ""}</option>}
                {modelsError && modelId !== defaultModelId && <option value={defaultModelId}>{defaultModelId}</option>}
                {models.map((entry) => <option key={txt(entry.id)} value={txt(entry.id)} disabled={entry.configured !== true}>{txt(entry.label)} · {txt(entry.provider)}{entry.configured !== true ? " · setup needed" : ""}</option>)}
                <option value="setup">Connect models…</option>
              </select></label>
              <Dictation key={selected} composer={composer} edit={editDraft} disabled={disabled || !selected || readOnly || unresolvedTarget} />
              {(input || attachments.ids.length > 0) && <button type="button" aria-label="Discard draft" title="Discard draft" className="composer-tool" disabled={disabled || attachments.busy} onClick={() => { editDraft(); replyDraft.write(); void Promise.all(attachments.ids.map((id) => api(`/chat-sessions/${encodeURIComponent(selected)}/attachments/${encodeURIComponent(id)}`, undefined, "DELETE").catch(() => {}))); attachments.clear(); }}><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 14h10l1-14M10 11v6m4-6v6"/></svg></button>}
              {runningTurn && <button type="button" aria-label="Cancel reply" title="Cancel reply" className="composer-tool" disabled={disabled} onClick={() => cancelTurn(runningTurn)}><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M6 6h12v12H6z"/></svg></button>}
              <button type="button" aria-label="Send message" title="Send message" className="composer-tool composer-send" disabled={modelUnavailable || disabled || (!input.trim() && !attachments.ids.length) || !attachments.ready || !selected || readOnly || unresolvedTarget || Boolean(reply.id && replyTarget?.id !== reply.id)} onClick={send}><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M12 20V4m-7 7 7-7 7 7"/></svg></button>
            </div>
          </form>
          <dialog ref={modelSetup} className="model-setup" aria-label="Connect models" onClose={() => setModelSetupOpen(false)}>
            {modelSetupOpen && <ModelAccounts api={api} onRefresh={refreshModels} onClose={() => { modelSetup.current?.close(); setModelSetupOpen(false); }} />}
          </dialog>
          <div id="chat-model-status" className="composer-model-status" role="status">
            {modelsLoading ? "Loading models…" : modelsError ? <>{modelsError} <button type="button" onClick={() => setModelsRevision((value) => value + 1)}>Retry models</button></> : modelUnavailable ? "This model is unavailable. Choose a configured model to send." : null}
            {selectedModel?.supportsResearch === false && " Hosted web research is unavailable for this model. Choose ChatGPT for deep research."}
            {modelNotice && <span role="alert">{modelNotice}</span>}
            {requestDraft.value && " Model is fixed while this send is awaiting confirmation."}
          </div>
          {context && <details className="chat-context"><summary>Last request context: {Number(context.characters).toLocaleString()} / {Number(context.limit).toLocaleString()} characters</summary>
            <p>Context preparation model calls: {Number(context.modelCalls)}. Character counts are not token counts.</p>
            {list(context, "sources").length ? <ul>{list(context, "sources").map((source, index) => <li key={`${txt(source.kind)}-${txt(source.id)}-${index}`}>{txt(source.title)} <span>({txt(source.kind)} / {txt(source.id)})</span></li>)}</ul> : <p>No saved sources included.</p>}
          </details>}
        </div>
      </section>
    </div>
  );
}
