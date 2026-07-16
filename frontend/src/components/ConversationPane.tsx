import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { motionSafeScrollBehavior } from "../motion";
import type { Conversation, EnrichedCitation, Message } from "../types";
import { CitationChip } from "./CitationChip";

interface ConversationPaneProps {
  conversations: Conversation[];
  selectedConversationId: string | null;
  messages: Message[];
  loading: boolean;
  active: boolean;
  streamedText: string;
  warnings: string[];
  status: string;
  error: string | null;
  activeResearchDate: string | null;
  lastEventId: string | null;
  selectedCitation: EnrichedCitation | null;
  onSelectConversation(id: string): void;
  onCreate(title: string): Promise<void>;
  onRename(title: string): Promise<void>;
  onDelete(): Promise<void>;
  onSend(question: string, asOf: string): Promise<void>;
  onCancel(): Promise<void>;
  onSelectCitation(citation: EnrichedCitation): void;
}

export function ConversationPane(props: ConversationPaneProps) {
  const selected = props.conversations.find(
    (conversation) => conversation.id === props.selectedConversationId,
  );
  const [creating, setCreating] = useState(false);
  const [createTitle, setCreateTitle] = useState("");
  const [menuOpen, setMenuOpen] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [renameTitle, setRenameTitle] = useState("");
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [question, setQuestion] = useState("");
  const [researchDate, setResearchDate] = useState(
    () => selected?.last_as_of ?? localCalendarDate(),
  );
  const messageEnd = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    setResearchDate(selected?.last_as_of ?? localCalendarDate());
  }, [selected?.last_as_of]);

  useEffect(() => {
    if (props.active || props.streamedText) {
      messageEnd.current?.scrollIntoView({ block: "end", behavior: motionSafeScrollBehavior() });
    }
  }, [props.active, props.streamedText, props.status]);

  async function create(event: FormEvent) {
    event.preventDefault();
    const title = createTitle.trim();
    if (!title) return;
    await props.onCreate(title);
    setCreateTitle("");
    setCreating(false);
  }

  async function rename(event: FormEvent) {
    event.preventDefault();
    const title = renameTitle.trim();
    if (!title) return;
    await props.onRename(title);
    setRenaming(false);
    setMenuOpen(false);
  }

  async function send(event: FormEvent) {
    event.preventDefault();
    const value = question.trim();
    if (!value || !researchDate || props.active) return;
    setQuestion("");
    await props.onSend(value, researchDate);
  }

  return (
    <section className="conversation-pane" aria-label="Research conversation">
      <aside className="conversation-history" aria-label="Conversation history">
        <div className="history-heading">
          <div>
            <span className="eyebrow">Research files</span>
            <h2>Conversations</h2>
          </div>
          <button className="icon-button" type="button" aria-label="New research" onClick={() => setCreating(true)}>
            <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 4v12M4 10h12" /></svg>
          </button>
        </div>

        {creating ? (
          <form className="inline-form" onSubmit={create}>
            <label htmlFor="conversation-title">Conversation title</label>
            <input
              id="conversation-title"
              autoFocus
              value={createTitle}
              onChange={(event) => setCreateTitle(event.target.value)}
              placeholder="e.g. Tariff classification"
            />
            <div className="inline-form__actions">
              <button type="submit">Create conversation</button>
              <button type="button" className="text-button" onClick={() => setCreating(false)}>Cancel</button>
            </div>
          </form>
        ) : null}

        <nav className="history-list" aria-label="Saved conversations">
          {props.conversations.map((conversation) => (
            <button
              type="button"
              key={conversation.id}
              className="history-item"
              aria-current={conversation.id === props.selectedConversationId ? "page" : undefined}
              onClick={() => props.onSelectConversation(conversation.id)}
            >
              <span className={`history-item__status status-${conversation.status}`} aria-hidden="true" />
              <span className="history-item__copy">
                <strong>{conversation.title}</strong>
                <small>{formatRelativeTime(conversation.updated_at)}</small>
              </span>
            </button>
          ))}
        </nav>

        <div className="history-footer">
          <span className="source-seal" aria-hidden="true">AU</span>
          <p>Authorised legislation<br /><span>Local research workspace</span></p>
        </div>
      </aside>

      <div className="conversation-main">
        <header className="conversation-header">
          <div>
            <span className="eyebrow">Current research</span>
            <h1>{selected?.title ?? "Choose a conversation"}</h1>
          </div>
          {selected ? (
            <div className="conversation-actions">
              <button
                type="button"
                className="icon-button"
                aria-label="Conversation actions"
                aria-expanded={menuOpen}
                onClick={() => setMenuOpen((value) => !value)}
              >
                <svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="4" cy="10" r="1.2" /><circle cx="10" cy="10" r="1.2" /><circle cx="16" cy="10" r="1.2" /></svg>
              </button>
              {menuOpen ? (
                <div className="action-menu">
                  <button
                    type="button"
                    onClick={() => {
                      setRenameTitle(selected.title);
                      setRenaming(true);
                      setConfirmingDelete(false);
                      setMenuOpen(false);
                    }}
                  >Rename conversation</button>
                  <button type="button" className="danger" onClick={() => { setConfirmingDelete(true); setRenaming(false); setMenuOpen(false); }}>
                    Delete conversation
                  </button>
                </div>
              ) : null}
            </div>
          ) : null}
        </header>

        {renaming ? (
          <form className="conversation-edit" onSubmit={rename}>
            <label htmlFor="rename-title">New conversation title</label>
            <input id="rename-title" autoFocus value={renameTitle} onChange={(event) => setRenameTitle(event.target.value)} />
            <button type="submit">Save name</button>
            <button type="button" className="text-button" onClick={() => setRenaming(false)}>Cancel</button>
          </form>
        ) : null}

        {confirmingDelete ? (
          <div className="delete-confirmation" role="alertdialog" aria-label="Confirm conversation deletion">
            <p>Delete this conversation and its saved research?</p>
            <button type="button" className="danger-button" onClick={async () => { await props.onDelete(); setConfirmingDelete(false); setMenuOpen(false); }}>
              Confirm delete
            </button>
            <button type="button" className="text-button" onClick={() => setConfirmingDelete(false)}>Keep conversation</button>
          </div>
        ) : null}

        <div className="message-list" aria-busy={props.loading || props.active}>
          {!selected ? (
            <EmptyConversation onCreate={() => setCreating(true)} />
          ) : props.loading ? (
            <div className="loading-state"><span className="spinner" /> Loading saved research…</div>
          ) : props.messages.length === 0 && !props.active ? (
            <ResearchWelcome />
          ) : (
            props.messages.map((item) => (
              <MessageCard
                key={item.id}
                message={item}
                selectedCitation={props.selectedCitation}
                onSelectCitation={props.onSelectCitation}
              />
            ))
          )}

          {props.active ? (
            <article className="message message-assistant message-streaming">
              <div className="message-avatar" aria-hidden="true">R</div>
              <div className="message-body">
                <span className="message-author">Research assistant</span>
                <ResearchDateBadge value={props.activeResearchDate} />
                {props.streamedText ? <SafeMarkdown>{props.streamedText}</SafeMarkdown> : null}
                <div className="research-status" data-testid="turn-stream" data-last-event-id={props.lastEventId ?? ""}>
                  <span className="status-pulse" aria-hidden="true" />
                  <span>{props.status || "Preparing research…"}</span>
                </div>
              </div>
            </article>
          ) : null}

          {props.warnings.map((warning) => (
            <div className="warning-card" key={warning}>
              <span className="warning-icon" aria-hidden="true">!</span>
              <div><strong>Legislation currency note</strong><p>{warning}</p></div>
            </div>
          ))}
          {props.error ? <div className="error-card" role="alert"><strong>Research interrupted</strong><span>{props.error}</span></div> : null}
          <div ref={messageEnd} />
        </div>

        <div className="status-live" aria-live="polite" aria-atomic="true">{props.status}</div>
        {selected ? (
          <form className="composer" onSubmit={send}>
            <label htmlFor="research-question">Ask about customs law</label>
            <div className="composer-date">
              <label htmlFor="research-date">Research date</label>
              <input
                id="research-date"
                type="date"
                required
                value={researchDate}
                disabled={props.active}
                onChange={(event) => setResearchDate(event.target.value)}
              />
              <span>Apply the law in force on this date</span>
            </div>
            <div className="composer-box">
              <textarea
                id="research-question"
                rows={2}
                value={question}
                disabled={props.active}
                onChange={(event) => setQuestion(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey) {
                    event.preventDefault();
                    event.currentTarget.form?.requestSubmit();
                  }
                }}
                placeholder="Ask about a provision, defined term, duty or cross-instrument issue…"
              />
              {props.active ? (
                <button type="button" className="stop-button" aria-label="Stop response" onClick={props.onCancel}>
                  <span aria-hidden="true" /> Stop
                </button>
              ) : (
                <button type="submit" className="send-button" disabled={!question.trim() || !researchDate}>
                  Send <svg viewBox="0 0 18 18" aria-hidden="true"><path d="m3 9 11-5-3.5 10-2-4.5L3 9Z" /></svg>
                </button>
              )}
            </div>
            <p>Grounded in the loaded authorised legislation. Verify currency before relying on an answer.</p>
          </form>
        ) : null}
      </div>
    </section>
  );
}

function MessageCard({
  message,
  selectedCitation,
  onSelectCitation,
}: {
  message: Message;
  selectedCitation: EnrichedCitation | null;
  onSelectCitation(citation: EnrichedCitation): void;
}) {
  const warnings = Array.isArray(message.structured_payload?.warnings)
    ? message.structured_payload.warnings
    : [];
  const blankContent = !message.content.trim();
  const storedError = typeof message.structured_payload?.error === "string"
    && message.structured_payload.error.trim()
    ? message.structured_payload.error
    : "The answer could not be completed.";
  const showBlankResponse = message.role === "assistant" && !message.failed && blankContent;
  return (
    <article className={`message message-${message.role}${message.failed ? " message-failed" : ""}`}>
      <div className="message-avatar" aria-hidden="true">{message.role === "assistant" ? "R" : "Y"}</div>
      <div className="message-body">
        <span className="message-author">{message.role === "assistant" ? "Research assistant" : "You"}</span>
        {message.role === "assistant" ? (
          <ResearchDateBadge value={message.structured_payload?.research_date} />
        ) : null}
        {message.failed && blankContent ? (
          <p>{storedError}</p>
        ) : showBlankResponse ? (
          <p>No response — I couldn’t answer this.</p>
        ) : (
          <SafeMarkdown>{message.content}</SafeMarkdown>
        )}
        {message.citations.length ? (
          <footer className="message-citations" aria-label="Answer citations">
            <span>Sources</span>
            <div>
              {message.citations.map((citation, index) => (
                <CitationChip
                  key={`${message.id}-${index}-${citationIdentity(citation)}`}
                  citation={citation}
                  selected={selectedCitation !== null && citationIdentity(selectedCitation) === citationIdentity(citation)}
                  ordinal={index + 1}
                  onSelect={onSelectCitation}
                />
              ))}
            </div>
          </footer>
        ) : null}
        {warnings.map((warning) => <p className="inline-warning" key={warning}>{warning}</p>)}
      </div>
    </article>
  );
}

function citationIdentity(citation: EnrichedCitation) {
  return `${citation.chunk_id}\u0000${citation.label}\u0000${citation.quote}`;
}

function ResearchDateBadge({ value }: { value: unknown }) {
  const formatted = formatResearchDate(value);
  return formatted ? <span className="research-date-badge">As at {formatted}</span> : null;
}

function formatResearchDate(value: unknown) {
  if (typeof value !== "string") return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const date = new Date(Date.UTC(year, month - 1, day));
  if (
    date.getUTCFullYear() !== year
    || date.getUTCMonth() !== month - 1
    || date.getUTCDate() !== day
  ) return null;
  return new Intl.DateTimeFormat("en-AU", {
    day: "numeric",
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  }).format(date);
}

function localCalendarDate() {
  const now = new Date();
  return [
    String(now.getFullYear()).padStart(4, "0"),
    String(now.getMonth() + 1).padStart(2, "0"),
    String(now.getDate()).padStart(2, "0"),
  ].join("-");
}

function SafeMarkdown({ children }: { children: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ href, children: linkChildren }) => (
            <a href={href} target="_blank" rel="noreferrer">{linkChildren}</a>
          ),
        }}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
}

function ResearchWelcome() {
  return (
    <div className="research-welcome">
      <span className="welcome-mark" aria-hidden="true">§</span>
      <span className="eyebrow">Start with the law</span>
      <h2>Ask a precise customs question</h2>
      <p>Try a section, a defined term, a tariff classification, or how provisions work across instruments.</p>
      <div className="prompt-examples">
        <span>“What is an authority to deal?”</span>
        <span>“How does section 71AAAI operate?”</span>
      </div>
    </div>
  );
}

function EmptyConversation({ onCreate }: { onCreate(): void }) {
  return (
    <div className="research-welcome">
      <span className="welcome-mark" aria-hidden="true">§</span>
      <h2>Open a research file</h2>
      <p>Create a conversation to keep questions, sources, and your place in the legislation together.</p>
      <button type="button" onClick={onCreate}>New research</button>
    </div>
  );
}

function formatRelativeTime(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Saved";
  return new Intl.DateTimeFormat("en-AU", { day: "numeric", month: "short" }).format(date);
}
