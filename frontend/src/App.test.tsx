import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { App } from "./App";
import type {
  Conversation,
  DocumentState,
  EnrichedCitation,
  Message,
  ResearchApi,
  SourceVersion,
  Turn,
  TurnEvent,
  TurnHandlers,
} from "./types";

const citation: EnrichedCitation = {
  chunk_id: "C1901A00006:71aaai:v1:c1",
  label: "Customs Act 1901 s 71AAAI",
  quote: "The Collector may grant an authority to deal",
  note: null,
  title: "Customs Act 1901",
  title_id: "C1901A00006",
  register_id: "C2026C00161",
  compilation_number: "C61",
  effective_from: "2026-03-28",
  effective_to: null,
  source_id: "c2026c00161-v1",
  source_pdf: "corpus/raw/customs-act-volume-1.pdf",
  pdf_page_start: 212,
  pdf_page_end: 212,
  highlight_quote: "Collector may grant an authority to deal",
};

const source: SourceVersion = {
  source_id: citation.source_id,
  title: "Customs Act 1901",
  title_id: "C1901A00006",
  register_id: "C2026C00161",
  compilation_number: "C61",
  compilation_date: "2026-03-28",
  effective_from: "2026-03-28",
  effective_to: null,
  volume: 1,
  contents: "Sections 1–183UC",
  source_docx: "corpus/raw/customs-act-volume-1.docx",
  source_pdf: citation.source_pdf,
  source_url: "https://www.legislation.gov.au/C1901A00006",
  docx_url: null,
  pdf_url: null,
  unincorporated_amendment_register_ids: [],
  instrument_kind: "act",
  amendment_status: "not_applicable",
};

const conversation: Conversation = {
  id: "conversation-1",
  title: "Authorities to deal",
  codex_session_id: null,
  status: "idle",
  created_at: "2026-07-17T00:00:00Z",
  updated_at: "2026-07-17T00:00:00Z",
  last_turn_id: null,
  last_as_of: "2026-06-30",
};

const secondConversation: Conversation = {
  ...conversation,
  id: "conversation-2",
  title: "Tariff classification",
  last_as_of: "2025-12-31",
};

function message(overrides: Partial<Message>): Message {
  return {
    id: "message-1",
    conversation_id: conversation.id,
    turn_id: null,
    role: "assistant",
    content: "An existing grounded answer.",
    structured_payload: null,
    failed: false,
    created_at: "2026-07-17T00:00:00Z",
    citations: [],
    ...overrides,
  };
}

class FakeApi implements ResearchApi {
  conversations = [conversation];
  messages = new Map([[conversation.id, [message({ id: "history-1" })]]]);
  handlers: TurnHandlers | null = null;
  savedStates: DocumentState[] = [];
  cancelled: string[] = [];
  renamed: string[] = [];
  deleted: string[] = [];
  subscriptionCount = 0;
  subscribedTurns: string[] = [];
  createdTurns: Array<{ conversationId: string; question: string; asOf: string }> = [];
  turnAsOfOverride: string | null = null;

  async listConversations() { return this.conversations; }
  async createConversation(title: string) {
    const created = { ...conversation, id: "conversation-2", title, last_as_of: null };
    this.conversations = [created, ...this.conversations];
    this.messages.set(created.id, []);
    return created;
  }
  async renameConversation(id: string, title: string) {
    this.renamed.push(title);
    const updated = { ...this.conversations.find((item) => item.id === id)!, title };
    this.conversations = this.conversations.map((item) => item.id === id ? updated : item);
    return updated;
  }
  async deleteConversation(id: string) {
    this.deleted.push(id);
    this.conversations = this.conversations.filter((item) => item.id !== id);
  }
  async listMessages(id: string) { return this.messages.get(id) ?? []; }
  async listSources() { return [source]; }
  async getDocumentState(): Promise<DocumentState | null> { return null; }
  async createTurn(id: string, question: string, asOf: string): Promise<Turn> {
    this.createdTurns.push({ conversationId: id, question, asOf });
    this.messages.set(id, [
      ...(this.messages.get(id) ?? []),
      message({ id: `user-${question}`, conversation_id: id, role: "user", content: question }),
    ]);
    return {
      id: "turn-1",
      conversation_id: id,
      state: "running",
      child_pid: null,
      error: null,
      as_of: this.turnAsOfOverride ?? asOf,
      created_at: "2026-07-17T00:00:01Z",
      updated_at: "2026-07-17T00:00:01Z",
    };
  }
  subscribe(turnId: string, handlers: TurnHandlers) {
    this.handlers = handlers;
    this.subscriptionCount += 1;
    this.subscribedTurns.push(turnId);
    return () => { this.handlers = null; };
  }
  async cancelTurn(id: string) { this.cancelled.push(id); }
  async saveDocumentState(_id: string, state: DocumentState) { this.savedStates.push(state); }

  emit(event: TurnEvent) { this.handlers?.onEvent(event); }
  disconnect(error = new Error("stream disconnected")) { this.handlers?.onDisconnect(error); }
}

function renderApp(api: FakeApi, initialEntry = "/research/conversation-1") {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <App api={api} readerPlaceholder />
    </MemoryRouter>,
  );
}

describe("research conversation workspace", () => {
  it("loads persisted history and opens the selected conversation", async () => {
    renderApp(new FakeApi());
    expect(await screen.findByText("An existing grounded answer.")).toBeVisible();
    expect(screen.getByRole("button", { name: /Authorities to deal/ })).toHaveAttribute("aria-current", "page");
  });

  it("shows a fallback for a blank completed assistant response", async () => {
    const api = new FakeApi();
    api.messages.set(conversation.id, [message({ content: "   " })]);

    renderApp(api);

    expect(await screen.findByText("No response — I couldn’t answer this.")).toBeVisible();
  });

  it("surfaces the real error for a failed blank assistant response", async () => {
    const api = new FakeApi();
    api.messages.set(conversation.id, [message({
      content: "",
      failed: true,
      structured_payload: { error: "Codex authentication failed" },
    })]);

    renderApp(api);

    expect(await screen.findByText("Codex authentication failed")).toBeVisible();
    expect(screen.queryByText("No response — I couldn’t answer this.")).not.toBeInTheDocument();
  });

  it("defaults a new conversation to the local calendar date without using UTC conversion", async () => {
    const api = new FakeApi();
    api.conversations = [{ ...conversation, last_as_of: null }];
    const now = new Date();
    const expected = [
      String(now.getFullYear()).padStart(4, "0"),
      String(now.getMonth() + 1).padStart(2, "0"),
      String(now.getDate()).padStart(2, "0"),
    ].join("-");
    const toISOString = vi.spyOn(Date.prototype, "toISOString").mockImplementation(() => {
      throw new Error("UTC conversion must not determine the research date");
    });

    try {
      renderApp(api);
      expect(await screen.findByLabelText("Research date")).toHaveValue(expected);
    } finally {
      toISOString.mockRestore();
    }
  });

  it("sends the selected date and displays the backend-confirmed active research date", async () => {
    const api = new FakeApi();
    api.turnAsOfOverride = "2026-07-02";
    const user = userEvent.setup();
    renderApp(api);
    await screen.findByText("An existing grounded answer.");

    const researchDate = screen.getByLabelText("Research date");
    await user.clear(researchDate);
    await user.type(researchDate, "2026-07-01");
    await user.type(screen.getByLabelText("Ask about customs law"), "What law applied then?");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(api.createdTurns).toEqual([{
      conversationId: conversation.id,
      question: "What law applied then?",
      asOf: "2026-07-01",
    }]);
    expect(await screen.findByText("As at 2 July 2026")).toBeVisible();
  });

  it("restores each conversation's persisted research date when routes change", async () => {
    const api = new FakeApi();
    api.conversations = [conversation, secondConversation];
    api.messages.set(secondConversation.id, []);
    const user = userEvent.setup();
    renderApp(api);

    const researchDate = await screen.findByLabelText("Research date");
    expect(researchDate).toHaveValue("2026-06-30");
    await user.click(screen.getByRole("button", { name: /Tariff classification/ }));
    await waitFor(() => expect(screen.getByLabelText("Research date")).toHaveValue("2025-12-31"));
    await user.click(screen.getByRole("button", { name: /Authorities to deal/ }));
    await waitFor(() => expect(screen.getByLabelText("Research date")).toHaveValue("2026-06-30"));
  });

  it("shows the backend-owned research date on persisted assistant answers", async () => {
    const api = new FakeApi();
    api.messages.set(conversation.id, [message({
      structured_payload: { research_date: "2026-07-01" },
    })]);
    renderApp(api);

    expect(await screen.findByText("As at 1 July 2026")).toBeVisible();
  });

  it("restores the saved reader view instead of reopening the latest citation", async () => {
    const api = new FakeApi();
    api.messages.set(conversation.id, [message({ citations: [citation] })]);
    api.getDocumentState = async () => ({
      source_id: citation.source_id,
      page: 77,
      zoom: 1.3,
      split_ratio: 0.51,
    });
    renderApp(api);

    await screen.findByText("An existing grounded answer.");
    expect(screen.getByTestId("reader-placeholder")).toHaveAttribute("data-page", "77");
  });

  it("creates, renames, and deletes conversations", async () => {
    const api = new FakeApi();
    const user = userEvent.setup();
    renderApp(api);
    await screen.findByText("An existing grounded answer.");

    await user.click(screen.getByRole("button", { name: "New research" }));
    await user.type(screen.getByLabelText("Conversation title"), "Tariff classification");
    await user.click(screen.getByRole("button", { name: "Create conversation" }));
    expect((await screen.findAllByText("Tariff classification")).length).toBeGreaterThan(0);

    await user.click(screen.getByRole("button", { name: "Conversation actions" }));
    await user.click(screen.getByRole("button", { name: "Rename conversation" }));
    expect(screen.getByRole("button", { name: "Conversation actions" })).toHaveAttribute("aria-expanded", "false");
    const rename = screen.getByLabelText("New conversation title");
    await user.clear(rename);
    await user.type(rename, "Classification advice");
    await user.click(screen.getByRole("button", { name: "Save name" }));
    expect(api.renamed).toEqual(["Classification advice"]);

    await user.click(screen.getByRole("button", { name: "Conversation actions" }));
    await user.click(screen.getByRole("button", { name: "Delete conversation" }));
    expect(screen.getByRole("button", { name: "Conversation actions" })).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("button", { name: "Delete conversation" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm delete" }));
    expect(api.deleted).toEqual(["conversation-2"]);
  });

  it("streams retrieval state, warnings, answer text, and selects a citation", async () => {
    const api = new FakeApi();
    const user = userEvent.setup();
    renderApp(api);
    await screen.findByText("An existing grounded answer.");

    await user.type(screen.getByLabelText("Ask about customs law"), "What is an authority to deal?");
    await user.click(screen.getByRole("button", { name: "Send" }));
    expect(screen.getByLabelText("Ask about customs law")).toBeDisabled();

    act(() => api.emit({ id: "1", type: "retrieval", data: { query: "authority", hits: [] } }));
    expect((await screen.findAllByText(/Searching legislation/)).length).toBeGreaterThan(0);
    act(() => api.emit({ id: "2", type: "warning", data: { message: "Read compilation C98 with C2026A00059." } }));
    expect(screen.getByText(/C98 with C2026A00059/)).toBeVisible();
    act(() => api.emit({ id: "3", type: "delta", data: { text: "Customs may grant an **authority to deal**." } }));
    expect(screen.getByText(/Customs may grant an/)).toBeVisible();
    act(() => api.emit({ id: "4", type: "citation", data: { ...citation } }));

    const answer = message({
      id: "answer-new",
      turn_id: "turn-1",
      content: "Customs may grant an **authority to deal**.",
      citations: [citation],
    });
    api.messages.set(conversation.id, [...(api.messages.get(conversation.id) ?? []), answer]);
    act(() => api.emit({ id: "5", type: "complete", data: { message_id: answer.id, citation_count: 1 } }));

    const chip = await screen.findByRole("button", { name: /Customs Act 1901 s 71AAAI/ });
    await user.click(chip);
    expect(screen.getByTestId("reader-placeholder")).toHaveAttribute("data-page", "212");
    expect(screen.getByTestId("reader-placeholder")).toHaveAttribute("data-source", citation.source_id);
    expect(screen.getByText("authority to deal", { selector: "strong" })).toBeVisible();
  });

  it("clears the streamed draft as soon as completion starts loading the persisted answer", async () => {
    const api = new FakeApi();
    const finalConversationRefresh = deferred<Conversation[]>();
    let conversationReads = 0;
    api.listConversations = async () => {
      conversationReads += 1;
      return conversationReads >= 3 ? finalConversationRefresh.promise : api.conversations;
    };
    const user = userEvent.setup();
    renderApp(api);
    await screen.findByText("An existing grounded answer.");
    await user.type(screen.getByLabelText("Ask about customs law"), "Completion handoff");
    await user.click(screen.getByRole("button", { name: "Send" }));

    act(() => api.emit({ id: "1", type: "delta", data: { text: "Grounded final answer." } }));
    api.messages.set(conversation.id, [
      message({
        id: "persisted-final",
        turn_id: "turn-1",
        content: "Grounded final answer.",
        citations: [citation],
      }),
    ]);
    act(() => api.emit({ id: "2", type: "complete", data: { message_id: "persisted-final", citation_count: 1 } }));

    await screen.findByRole("button", { name: /Customs Act 1901 s 71AAAI/ });
    expect(screen.getAllByText("Grounded final answer.")).toHaveLength(1);

    act(() => finalConversationRefresh.resolve(api.conversations));
    await waitFor(() => expect(screen.getByLabelText("Ask about customs law")).toBeEnabled());
    expect(screen.getByText("Grounded final answer.")).toBeVisible();
  });

  it("renders Markdown without executing embedded HTML", async () => {
    const api = new FakeApi();
    api.messages.set(conversation.id, [message({ content: "**Safe** <script>window.pwned=true</script>" })]);
    renderApp(api);
    expect(await screen.findByText("Safe", { selector: "strong" })).toBeVisible();
    expect(document.querySelector("script")).toBeNull();
    expect(screen.getByText(/window\.pwned=true/)).toBeVisible();
  });

  it("cancels an active turn and reports failed streams", async () => {
    const api = new FakeApi();
    const user = userEvent.setup();
    renderApp(api);
    await screen.findByText("An existing grounded answer.");
    await user.type(screen.getByLabelText("Ask about customs law"), "Long question");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await user.click(screen.getByRole("button", { name: "Stop response" }));
    expect(api.cancelled).toEqual(["turn-1"]);

    await user.type(screen.getByLabelText("Ask about customs law"), "Retry");
    await user.click(screen.getByRole("button", { name: "Send" }));
    act(() => api.emit({ id: "7", type: "error", data: { message: "Codex authentication failed" } }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Codex authentication failed");
  });

  it("retains the last delivered SSE event ID while the native stream reconnects", async () => {
    const api = new FakeApi();
    const user = userEvent.setup();
    renderApp(api);
    await screen.findByText("An existing grounded answer.");
    await user.type(screen.getByLabelText("Ask about customs law"), "Question");
    await user.click(screen.getByRole("button", { name: "Send" }));
    act(() => api.emit({ id: "9", type: "status", data: { event: "turn.started" } }));
    act(() => api.disconnect());
    expect(screen.getByTestId("turn-stream")).toHaveAttribute("data-last-event-id", "9");
    expect((await screen.findAllByText(/Reconnecting to the research stream/)).length).toBeGreaterThan(0);
    expect(api.subscriptionCount).toBe(1);
  });

  it("resubscribes to a persisted running turn on reload without duplicating its user message", async () => {
    const api = new FakeApi();
    api.conversations = [{ ...conversation, status: "running", last_turn_id: "turn-inflight" }];
    api.messages.set(conversation.id, [
      message({ id: "persisted-question", role: "user", content: "Persisted question" }),
    ]);
    renderApp(api);

    await waitFor(() => expect(api.subscribedTurns).toEqual(["turn-inflight"]));
    expect(screen.getAllByText("Persisted question")).toHaveLength(1);
    act(() => api.emit({ id: "3", type: "delta", data: { text: "Replayed partial answer" } }));
    expect(await screen.findByText("Replayed partial answer")).toBeVisible();
    expect(screen.getByTestId("turn-stream")).toHaveAttribute("data-last-event-id", "3");
  });

  it("ignores a stale conversation load after the user rapidly changes routes", async () => {
    const api = new FakeApi();
    const delayedFirstLoad = deferred<Message[]>();
    api.conversations = [conversation, secondConversation];
    api.messages.set(secondConversation.id, [message({
      id: "second-history",
      conversation_id: secondConversation.id,
      content: "The second conversation is current.",
    })]);
    api.listMessages = async (id: string) => id === conversation.id
      ? delayedFirstLoad.promise
      : api.messages.get(id) ?? [];
    const user = userEvent.setup();
    renderApp(api);

    await user.click(await screen.findByRole("button", { name: /Tariff classification/ }));
    expect(await screen.findByText("The second conversation is current.")).toBeVisible();
    delayedFirstLoad.resolve([message({ id: "late-first", content: "Late first conversation result." })]);

    await waitFor(() => expect(screen.queryByText("Late first conversation result.")).not.toBeInTheDocument());
    expect(screen.getByText("The second conversation is current.")).toBeVisible();
  });

  it("does not let an old conversation completion overwrite the newly selected conversation", async () => {
    const api = new FakeApi();
    api.conversations = [conversation, secondConversation];
    api.messages.set(secondConversation.id, [message({
      id: "second-history",
      conversation_id: secondConversation.id,
      content: "Classification workspace message.",
    })]);
    const user = userEvent.setup();
    renderApp(api);
    await screen.findByText("An existing grounded answer.");

    await user.type(screen.getByLabelText("Ask about customs law"), "Question in the first conversation");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await user.click(screen.getByRole("button", { name: /Tariff classification/ }));
    expect(await screen.findByText("Classification workspace message.")).toBeVisible();

    api.messages.set(conversation.id, [message({ id: "late-answer", content: "Old conversation completed answer." })]);
    act(() => api.emit({ id: "8", type: "complete", data: { message_id: "late-answer", citation_count: 0 } }));

    await waitFor(() => expect(screen.queryByText("Old conversation completed answer.")).not.toBeInTheDocument());
    expect(screen.getByText("Classification workspace message.")).toBeVisible();
  });

  it("activates citation chips from the keyboard", async () => {
    const api = new FakeApi();
    api.messages.set(conversation.id, [message({ citations: [citation] })]);
    const user = userEvent.setup();
    renderApp(api);
    const chip = await screen.findByRole("button", { name: /Customs Act 1901 s 71AAAI/ });
    chip.focus();
    await user.keyboard("{Enter}");
    expect(screen.getByTestId("reader-placeholder")).toHaveAttribute("data-page", "212");
  });

  it("distinguishes separate citations that refer to the same source chunk", async () => {
    const api = new FakeApi();
    const secondCitation = {
      ...citation,
      label: "Customs Act 1901 s 71AAAI(2)",
      quote: "An authority under subsection (1) is subject to conditions.",
      highlight_quote: "authority under subsection (1) is subject to conditions",
    };
    api.messages.set(conversation.id, [message({ citations: [citation, secondCitation] })]);
    const user = userEvent.setup();
    renderApp(api);

    const first = await screen.findByRole("button", { name: /s 71AAAI, page 212/ });
    const second = screen.getByRole("button", { name: /s 71AAAI\(2\), page 212/ });
    await user.click(second);

    expect(first).toHaveAttribute("aria-pressed", "false");
    expect(second).toHaveAttribute("aria-pressed", "true");
  });

  it("provides labelled Chat and PDF tabs for compact layouts", async () => {
    renderApp(new FakeApi());
    await screen.findByText("An existing grounded answer.");
    const tabs = screen.getByRole("tablist", { name: "Workspace view" });
    expect(within(tabs).getByRole("tab", { name: "Chat" })).toHaveAttribute("aria-selected", "true");
    expect(within(tabs).getByRole("tab", { name: "PDF" })).toBeVisible();
  });

  it("makes the inactive compact pane inert and moves focus to the cited PDF", async () => {
    const originalMatchMedia = window.matchMedia;
    window.matchMedia = vi.fn().mockReturnValue({
      matches: true,
      media: "(max-width: 899px)",
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    });
    try {
      const api = new FakeApi();
      api.messages.set(conversation.id, [message({ citations: [citation] })]);
      const user = userEvent.setup();
      renderApp(api);
      const citationChip = await screen.findByRole("button", { name: /Customs Act 1901 s 71AAAI/ });

      await user.click(citationChip);

      expect(screen.getByTestId("chat-pane")).toHaveAttribute("aria-hidden", "true");
      expect(screen.getByTestId("chat-pane")).toHaveAttribute("inert");
      expect(screen.getByTestId("pdf-pane")).toHaveFocus();
    } finally {
      window.matchMedia = originalMatchMedia;
    }
  });

  it("changes the split with the keyboard and persists it", async () => {
    const api = new FakeApi();
    const user = userEvent.setup();
    renderApp(api);
    await screen.findByText("An existing grounded answer.");
    const divider = screen.getByRole("separator", { name: "Resize conversation and document panes" });
    divider.focus();
    await user.keyboard("{ArrowRight}{ArrowRight}");
    await waitFor(() => expect(api.savedStates.at(-1)?.split_ratio).toBeGreaterThan(0.43));
  });

  it("does not animate message scrolling when reduced motion is requested", async () => {
    const originalMatchMedia = window.matchMedia;
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: query === "(prefers-reduced-motion: reduce)",
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));
    const scrollIntoView = vi.mocked(HTMLElement.prototype.scrollIntoView);
    scrollIntoView.mockClear();
    try {
      const user = userEvent.setup();
      renderApp(new FakeApi());
      await screen.findByText("An existing grounded answer.");
      await user.type(screen.getByLabelText("Ask about customs law"), "Reduced motion question");
      await user.click(screen.getByRole("button", { name: "Send" }));

      await waitFor(() => expect(scrollIntoView).toHaveBeenCalledWith({ block: "end", behavior: "auto" }));
    } finally {
      window.matchMedia = originalMatchMedia;
    }
  });
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((promiseResolve) => { resolve = promiseResolve; });
  return { promise, resolve };
}
