import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { useLocation, useNavigate } from "react-router-dom";

import { createHttpApi } from "./api";
import { ConversationPane } from "./components/ConversationPane";
import { PdfReader } from "./components/PdfReader";
import type {
  Conversation,
  DocumentState,
  EnrichedCitation,
  Message,
  PdfDocumentLoader,
  ResearchApi,
  SourceVersion,
  TurnEvent,
} from "./types";

interface TurnView {
  id: string | null;
  active: boolean;
  lastEventId: string | null;
  streamedText: string;
  warnings: string[];
  status: string;
  error: string | null;
  researchDate: string | null;
}

interface ConversationSnapshot {
  conversationId: string;
  messages: Message[];
  citation: EnrichedCitation | null;
  documentState: DocumentState;
}

export interface AppProps {
  api?: ResearchApi;
  pdfLoader?: PdfDocumentLoader;
  readerPlaceholder?: boolean;
}

const DEFAULT_DOCUMENT_STATE: DocumentState = {
  source_id: null,
  page: 1,
  zoom: 1,
  split_ratio: 0.43,
};
const DEFAULT_API = createHttpApi();
const EMPTY_TURN_VIEW: TurnView = {
  id: null,
  active: false,
  lastEventId: null,
  streamedText: "",
  warnings: [],
  status: "",
  error: null,
  researchDate: null,
};

export function App({
  api = DEFAULT_API,
  pdfLoader,
  readerPlaceholder = false,
}: AppProps) {
  const location = useLocation();
  const navigate = useNavigate();
  const routeConversationId = decodeConversationId(location.pathname);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [messages, setMessages] = useState<Message[]>([]);
  const [sources, setSources] = useState<SourceVersion[]>([]);
  const [documentState, setDocumentState] = useState(DEFAULT_DOCUMENT_STATE);
  const [selectedCitation, setSelectedCitation] = useState<EnrichedCitation | null>(null);
  const [loadedConversationId, setLoadedConversationId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [workspaceError, setWorkspaceError] = useState<string | null>(null);
  const [turnViews, setTurnViews] = useState<Record<string, TurnView>>({});
  const [compactPane, setCompactPane] = useState<"chat" | "pdf">("chat");
  const compactLayout = useMediaQuery("(max-width: 899px)");
  const subscriptions = useRef(new Map<string, () => void>());
  const selectedConversation = useRef<string | null>(routeConversationId);
  const pendingMessageOrdinal = useRef(0);
  const workspace = useRef<HTMLElement>(null);
  const pdfPane = useRef<HTMLDivElement>(null);
  const focusPdfAfterCitation = useRef(false);
  selectedConversation.current = routeConversationId;

  useEffect(() => {
    let current = true;
    void Promise.all([api.listConversations(), api.listSources()])
      .then(([loadedConversations, loadedSources]) => {
        if (!current) return;
        setConversations(loadedConversations);
        setSources(loadedSources);
        setWorkspaceError(null);
        if (!routeConversationId && loadedConversations[0]) {
          navigate(`/research/${encodeURIComponent(loadedConversations[0].id)}`, { replace: true });
        }
      })
      .catch((error: unknown) => {
        if (current) setWorkspaceError(errorMessage(error));
      })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [api, navigate, routeConversationId]);

  const loadConversation = useCallback(
    async (conversationId: string): Promise<ConversationSnapshot> => {
      const [loadedMessages, savedState] = await Promise.all([
        api.listMessages(conversationId),
        api.getDocumentState(conversationId),
      ]);
      const lastCitation = [...loadedMessages]
        .reverse()
        .flatMap((message) => message.citations)
        .at(0) ?? null;
      return {
        conversationId,
        messages: loadedMessages,
        citation: savedState ? null : lastCitation,
        documentState: savedState ?? {
          ...DEFAULT_DOCUMENT_STATE,
          source_id: lastCitation?.source_id ?? null,
          page: lastCitation?.pdf_page_start ?? 1,
        },
      };
    },
    [api],
  );

  const applyConversation = useCallback((snapshot: ConversationSnapshot) => {
    setMessages(snapshot.messages);
    setSelectedCitation(snapshot.citation);
    setDocumentState(snapshot.documentState);
    setLoadedConversationId(snapshot.conversationId);
  }, []);

  useEffect(() => {
    if (!routeConversationId) return;
    let current = true;
    setLoading(true);
    void loadConversation(routeConversationId)
      .then((snapshot) => { if (current) applyConversation(snapshot); })
      .catch((error: unknown) => { if (current) setWorkspaceError(errorMessage(error)); })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [applyConversation, loadConversation, routeConversationId]);

  useEffect(() => () => {
    for (const unsubscribe of subscriptions.current.values()) unsubscribe();
    subscriptions.current.clear();
  }, []);

  useEffect(() => {
    if (!compactLayout || compactPane !== "pdf" || !focusPdfAfterCitation.current) return;
    focusPdfAfterCitation.current = false;
    pdfPane.current?.focus({ preventScroll: true });
  }, [compactLayout, compactPane]);

  const refreshConversations = useCallback(async () => {
    setConversations(await api.listConversations());
  }, [api]);

  const updateTurnView = useCallback(
    (conversationId: string, update: (current: TurnView) => TurnView) => {
      setTurnViews((current) => ({
        ...current,
        [conversationId]: update(current[conversationId] ?? EMPTY_TURN_VIEW),
      }));
    },
    [],
  );

  const closeSubscription = useCallback((turnId: string) => {
    subscriptions.current.get(turnId)?.();
    subscriptions.current.delete(turnId);
  }, []);

  async function createConversation(title: string) {
    try {
      const created = await api.createConversation(title);
      setConversations((current) => [created, ...current]);
      navigate(`/research/${encodeURIComponent(created.id)}`);
      setWorkspaceError(null);
    } catch (error) {
      setWorkspaceError(errorMessage(error));
    }
  }

  async function renameConversation(title: string) {
    if (!routeConversationId) return;
    try {
      const updated = await api.renameConversation(routeConversationId, title);
      setConversations((current) => current.map((item) => item.id === updated.id ? updated : item));
    } catch (error) {
      setWorkspaceError(errorMessage(error));
    }
  }

  async function deleteConversation() {
    if (!routeConversationId) return;
    try {
      await api.deleteConversation(routeConversationId);
      const remaining = conversations.filter((item) => item.id !== routeConversationId);
      setConversations(remaining);
      setMessages([]);
      navigate(remaining[0] ? `/research/${encodeURIComponent(remaining[0].id)}` : "/research", { replace: true });
    } catch (error) {
      setWorkspaceError(errorMessage(error));
    }
  }

  async function sendQuestion(question: string, asOf: string) {
    if (!routeConversationId || turnViews[routeConversationId]?.active) return;
    updateTurnView(routeConversationId, () => ({
      ...EMPTY_TURN_VIEW,
      active: true,
      status: "Preparing grounded research…",
    }));
    pendingMessageOrdinal.current += 1;
    const optimistic: Message = {
      id: `pending-${pendingMessageOrdinal.current}`,
      conversation_id: routeConversationId,
      turn_id: null,
      role: "user",
      content: question,
      structured_payload: null,
      failed: false,
      created_at: new Date().toISOString(),
      citations: [],
    };
    setMessages((current) => [...current, optimistic]);

    try {
      const turn = await api.createTurn(routeConversationId, question, asOf);
      updateTurnView(routeConversationId, (current) => ({
        ...current,
        researchDate: turn.as_of,
      }));
      subscribeToTurn(turn.id, routeConversationId);
      await refreshConversations();
    } catch (error) {
      updateTurnView(routeConversationId, (current) => ({
        ...current,
        active: false,
        error: errorMessage(error),
        status: "",
      }));
    }
  }

  const refreshSelectedConversation = useCallback(async (conversationId: string) => {
    if (selectedConversation.current !== conversationId) return;
    const snapshot = await loadConversation(conversationId);
    if (selectedConversation.current === conversationId) applyConversation(snapshot);
  }, [applyConversation, loadConversation]);

  const handleTurnEvent = useCallback(async (
    event: TurnEvent,
    conversationId: string,
    turnId: string,
  ) => {
    updateTurnView(conversationId, (current) => current.id && current.id !== turnId
      ? current
      : { ...current, id: turnId, active: true, lastEventId: event.id || current.lastEventId });
    switch (event.type) {
      case "retrieval": {
        const hits = Array.isArray(event.data.hits) ? event.data.hits.length : 0;
        updateTurnView(conversationId, (current) => current.id === turnId
          ? {
              ...current,
              researchDate: typeof event.data.as_of === "string"
                ? event.data.as_of
                : current.researchDate,
              status: hits ? `Searching legislation · ${hits} relevant sources found` : "Searching legislation…",
            }
          : current);
        break;
      }
      case "status":
        updateTurnView(conversationId, (current) => current.id === turnId
          ? { ...current, status: statusLabel(event.data.event) }
          : current);
        break;
      case "delta":
        updateTurnView(conversationId, (current) => current.id === turnId
          ? {
              ...current,
              streamedText: typeof event.data.text === "string"
                ? current.streamedText + event.data.text
                : current.streamedText,
              status: "Drafting a source-grounded answer…",
            }
          : current);
        break;
      case "warning":
        if (typeof event.data.message === "string") {
          const warning = event.data.message;
          updateTurnView(conversationId, (current) => current.id === turnId && !current.warnings.includes(warning)
            ? { ...current, warnings: [...current.warnings, warning] }
            : current);
        }
        break;
      case "citation": {
        const citation = event.data as unknown as EnrichedCitation;
        if (
          selectedConversation.current === conversationId
          && citation.source_id
          && citation.chunk_id
        ) setSelectedCitation((current) => current ?? citation);
        break;
      }
      case "complete": {
        updateTurnView(conversationId, (current) => current.id === turnId
          ? { ...current, streamedText: "", status: "Finalising grounded answer…" }
          : current);
        closeSubscription(turnId);
        await refreshSelectedConversation(conversationId).catch(() => undefined);
        await refreshConversations().catch(() => undefined);
        updateTurnView(conversationId, (current) => current.id === turnId
          ? { ...current, id: null, active: false, streamedText: "", status: "Research complete" }
          : current);
        break;
      }
      case "error": {
        closeSubscription(turnId);
        await refreshSelectedConversation(conversationId).catch(() => undefined);
        await refreshConversations().catch(() => undefined);
        updateTurnView(conversationId, (current) => current.id === turnId
          ? {
              ...current,
              id: null,
              active: false,
              error: typeof event.data.message === "string" ? event.data.message : "The research turn failed",
              status: "",
            }
          : current);
        break;
      }
      case "cancelled": {
        closeSubscription(turnId);
        await refreshConversations().catch(() => undefined);
        updateTurnView(conversationId, (current) => current.id === turnId
          ? { ...current, id: null, active: false, streamedText: "", status: "Response stopped" }
          : current);
        break;
      }
    }
  }, [closeSubscription, refreshConversations, refreshSelectedConversation, updateTurnView]);

  const subscribeToTurn = useCallback((turnId: string, conversationId: string) => {
    if (subscriptions.current.has(turnId)) return;
    updateTurnView(conversationId, (current) => ({
      ...current,
      id: turnId,
      active: true,
      lastEventId: null,
      error: null,
    }));
    const unsubscribe = api.subscribe(turnId, {
      onEvent: (event) => { void handleTurnEvent(event, conversationId, turnId); },
      onDisconnect: () => updateTurnView(conversationId, (current) => current.id === turnId
        ? { ...current, status: "Reconnecting to the research stream…" }
        : current),
    });
    subscriptions.current.set(turnId, unsubscribe);
  }, [api, handleTurnEvent, updateTurnView]);

  async function cancelTurn() {
    if (!routeConversationId) return;
    const currentTurn = turnViews[routeConversationId];
    if (!currentTurn?.active || !currentTurn.id) return;
    try {
      await api.cancelTurn(currentTurn.id);
      closeSubscription(currentTurn.id);
      await refreshConversations();
      updateTurnView(routeConversationId, (view) => view.id === currentTurn.id
        ? { ...view, id: null, active: false, streamedText: "", status: "Response stopped" }
        : view);
    } catch (error) {
      updateTurnView(routeConversationId, (view) => ({ ...view, error: errorMessage(error) }));
    }
  }

  useEffect(() => {
    const selected = conversations.find((item) => item.id === routeConversationId);
    const view = routeConversationId ? turnViews[routeConversationId] : null;
    if (
      !selected?.last_turn_id
      || selected.status !== "running"
      || view?.active
      || subscriptions.current.has(selected.last_turn_id)
    ) return;
    updateTurnView(selected.id, () => ({
      ...EMPTY_TURN_VIEW,
      active: true,
      researchDate: selected.last_as_of,
      status: "Reconnecting to the active research turn…",
    }));
    subscribeToTurn(selected.last_turn_id, selected.id);
  }, [conversations, routeConversationId, subscribeToTurn, turnViews, updateTurnView]);

  const persistDocumentState = useCallback(
    (next: DocumentState) => {
      setDocumentState(next);
      if (routeConversationId) void api.saveDocumentState(routeConversationId, next).catch(() => undefined);
    },
    [api, routeConversationId],
  );

  function selectCitation(citation: EnrichedCitation) {
    setSelectedCitation(citation);
    focusPdfAfterCitation.current = true;
    setCompactPane("pdf");
    persistDocumentState({
      ...effectiveDocumentState,
      source_id: citation.source_id,
      page: citation.pdf_page_start ?? 1,
    });
  }

  const updateReaderState = useCallback(
    (next: Pick<DocumentState, "source_id" | "page" | "zoom">) => {
      setDocumentState((current) => {
        const updated = { ...current, ...next };
        if (routeConversationId) void api.saveDocumentState(routeConversationId, updated).catch(() => undefined);
        return updated;
      });
    },
    [api, routeConversationId],
  );

  function changeSplit(nextRatio: number) {
    persistDocumentState({ ...effectiveDocumentState, split_ratio: clamp(nextRatio, 0.3, 0.7) });
  }

  function startResize(event: ReactPointerEvent<HTMLDivElement>) {
    const element = workspace.current;
    if (!element) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    const move = (moveEvent: PointerEvent) => {
      const bounds = element.getBoundingClientRect();
      if (bounds.width) changeSplit((moveEvent.clientX - bounds.left) / bounds.width);
    };
    const stop = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop, { once: true });
  }

  const effectiveDocumentState: DocumentState = {
    ...documentState,
    source_id: documentState.source_id ?? sources[0]?.source_id ?? null,
  };
  const selectedTurnView = routeConversationId
    ? turnViews[routeConversationId] ?? EMPTY_TURN_VIEW
    : EMPTY_TURN_VIEW;
  const conversationReady = !routeConversationId || loadedConversationId === routeConversationId;
  const gridStyle = { "--conversation-ratio": effectiveDocumentState.split_ratio } as CSSProperties;

  return (
    <div className="app-shell">
      <header className="app-header">
        <div className="brand-lockup">
          <span className="brand-mark" aria-hidden="true"><span>§</span></span>
          <div><strong>Customs Law</strong><span>Research Desk</span></div>
        </div>
        <div className="app-context">
          <span className="connection-dot" aria-hidden="true" />
          <span>Local corpus</span>
          <span className="context-divider" />
          <span>Authorised Commonwealth legislation</span>
        </div>
        <div className="workspace-tabs" role="tablist" aria-label="Workspace view">
          <button id="chat-tab" type="button" role="tab" aria-controls="chat-pane" aria-selected={compactPane === "chat"} onClick={() => setCompactPane("chat")}>Chat</button>
          <button id="pdf-tab" type="button" role="tab" aria-controls="pdf-pane" aria-selected={compactPane === "pdf"} onClick={() => setCompactPane("pdf")}>PDF</button>
        </div>
      </header>

      {workspaceError ? <div className="workspace-error" role="alert"><strong>Workspace unavailable</strong>{workspaceError}</div> : null}
      <main ref={workspace} className={`workspace workspace-${compactPane}`} style={gridStyle}>
        <div
          id="chat-pane"
          data-testid="chat-pane"
          className="workspace-chat"
          role="tabpanel"
          aria-labelledby="chat-tab"
          aria-hidden={compactLayout && compactPane !== "chat" ? true : undefined}
          inert={compactLayout && compactPane !== "chat" ? true : undefined}
        >
          <ConversationPane
            key={routeConversationId ?? "no-conversation"}
            conversations={conversations}
            selectedConversationId={routeConversationId}
            messages={messages}
            loading={loading || !conversationReady}
            active={selectedTurnView.active}
            streamedText={selectedTurnView.streamedText}
            warnings={selectedTurnView.warnings}
            status={selectedTurnView.status}
            error={selectedTurnView.error}
            activeResearchDate={selectedTurnView.researchDate}
            lastEventId={selectedTurnView.lastEventId}
            selectedCitation={selectedCitation}
            onSelectConversation={(id) => navigate(`/research/${encodeURIComponent(id)}`)}
            onCreate={createConversation}
            onRename={renameConversation}
            onDelete={deleteConversation}
            onSend={sendQuestion}
            onCancel={cancelTurn}
            onSelectCitation={selectCitation}
          />
        </div>
        <div
          className="workspace-divider"
          role="separator"
          aria-label="Resize conversation and document panes"
          aria-orientation="vertical"
          aria-valuemin={30}
          aria-valuemax={70}
          aria-valuenow={Math.round(effectiveDocumentState.split_ratio * 100)}
          tabIndex={0}
          onPointerDown={startResize}
          onKeyDown={(event) => {
            if (event.key === "ArrowLeft") { event.preventDefault(); changeSplit(effectiveDocumentState.split_ratio - 0.02); }
            if (event.key === "ArrowRight") { event.preventDefault(); changeSplit(effectiveDocumentState.split_ratio + 0.02); }
            if (event.key === "Home") { event.preventDefault(); changeSplit(0.3); }
            if (event.key === "End") { event.preventDefault(); changeSplit(0.7); }
          }}
        ><span /></div>
        <div
          ref={pdfPane}
          id="pdf-pane"
          data-testid="pdf-pane"
          className="workspace-pdf"
          role="tabpanel"
          aria-labelledby="pdf-tab"
          aria-hidden={compactLayout && compactPane !== "pdf" ? true : undefined}
          inert={compactLayout && compactPane !== "pdf" ? true : undefined}
          tabIndex={compactLayout ? -1 : undefined}
        >
          {!conversationReady ? (
            <div className="reader-loading"><span className="spinner" /> Loading saved document view…</div>
          ) : readerPlaceholder ? (
            <div
              className="reader-placeholder"
              data-testid="reader-placeholder"
              data-page={selectedCitation?.pdf_page_start ?? effectiveDocumentState.page}
              data-source={selectedCitation?.source_id ?? effectiveDocumentState.source_id ?? ""}
            />
          ) : (
            <PdfReader
              key={routeConversationId ?? "unselected"}
              citation={selectedCitation}
              sources={sources}
              initialState={effectiveDocumentState}
              loadDocument={pdfLoader}
              onStateChange={updateReaderState}
            />
          )}
        </div>
      </main>
    </div>
  );
}

function decodeConversationId(pathname: string) {
  const match = /^\/research\/([^/]+)\/?$/.exec(pathname);
  if (!match) return null;
  try { return decodeURIComponent(match[1]); } catch { return null; }
}

function statusLabel(event: unknown) {
  if (event === "process.started") return "Codex is reviewing the selected legislation…";
  if (event === "turn.started") return "Analysing the legislative context…";
  return "Researching within the supplied sources…";
}

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "An unexpected error occurred";
}

function clamp(value: number, minimum: number, maximum: number) {
  return Math.min(maximum, Math.max(minimum, value));
}

function useMediaQuery(query: string) {
  const readMatch = () => typeof window !== "undefined"
    && typeof window.matchMedia === "function"
    && window.matchMedia(query).matches;
  const [matches, setMatches] = useState(readMatch);

  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const media = window.matchMedia(query);
    const update = () => setMatches(media.matches);
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, [query]);

  return matches;
}
