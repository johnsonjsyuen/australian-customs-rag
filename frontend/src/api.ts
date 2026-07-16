import type {
  Conversation,
  DocumentState,
  Message,
  ResearchApi,
  SourceVersion,
  Turn,
  TurnEvent,
  TurnEventType,
  TurnHandlers,
} from "./types";

interface ProblemDetail {
  title?: string;
  detail?: string;
  status?: number;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

type EventSourceFactory = (url: string) => EventSource;

const EVENT_TYPES: TurnEventType[] = [
  "retrieval",
  "status",
  "delta",
  "citation",
  "warning",
  "complete",
  "error",
  "cancelled",
];

export class HttpResearchApi implements ResearchApi {
  private readonly lastEventIds = new Map<string, string>();

  constructor(
    private readonly baseUrl = "",
    private readonly eventSourceFactory: EventSourceFactory = (url) => new EventSource(url),
  ) {}

  listConversations() {
    return this.request<Conversation[]>("/api/conversations");
  }

  createConversation(title: string) {
    return this.request<Conversation>("/api/conversations", {
      method: "POST",
      body: JSON.stringify({ title }),
    });
  }

  renameConversation(conversationId: string, title: string) {
    return this.request<Conversation>(`/api/conversations/${encodeURIComponent(conversationId)}`, {
      method: "PATCH",
      body: JSON.stringify({ title }),
    });
  }

  async deleteConversation(conversationId: string) {
    await this.request<void>(`/api/conversations/${encodeURIComponent(conversationId)}`, {
      method: "DELETE",
    });
  }

  listMessages(conversationId: string) {
    return this.request<Message[]>(
      `/api/conversations/${encodeURIComponent(conversationId)}/messages`,
    );
  }

  listSources() {
    return this.request<SourceVersion[]>("/api/sources");
  }

  async getDocumentState(conversationId: string) {
    try {
      const state = await this.request<DocumentState & { conversation_id: string }>(
        `/api/conversations/${encodeURIComponent(conversationId)}/document-state`,
      );
      return {
        source_id: state.source_id,
        page: state.page,
        zoom: state.zoom,
        split_ratio: state.split_ratio,
      };
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) return null;
      throw error;
    }
  }

  createTurn(conversationId: string, question: string, asOf: string) {
    return this.request<Turn>(
      `/api/conversations/${encodeURIComponent(conversationId)}/turns`,
      { method: "POST", body: JSON.stringify({ question, as_of: asOf }) },
    );
  }

  subscribe(turnId: string, handlers: TurnHandlers) {
    const encodedTurn = encodeURIComponent(turnId);
    const source = this.eventSourceFactory(`${this.baseUrl}/api/turns/${encodedTurn}/events`);
    const listeners = new Map<TurnEventType, EventListener>();

    for (const type of EVENT_TYPES) {
      const listener: EventListener = (raw) => {
        const event = raw as MessageEvent<string>;
        try {
          const data = JSON.parse(event.data) as Record<string, unknown>;
          const id = event.lastEventId || this.lastEventIds.get(turnId) || "";
          if (id) this.lastEventIds.set(turnId, id);
          handlers.onEvent({ id, type, data } satisfies TurnEvent);
        } catch {
          handlers.onDisconnect(new Error(`Invalid ${type} event from research stream`));
        }
      };
      listeners.set(type, listener);
      source.addEventListener(type, listener);
    }
    source.onerror = () => {
      handlers.onDisconnect(new Error("Research stream disconnected; reconnecting"));
    };

    return () => {
      for (const [type, listener] of listeners) source.removeEventListener(type, listener);
      source.close();
    };
  }

  async cancelTurn(turnId: string) {
    await this.request<void>(`/api/turns/${encodeURIComponent(turnId)}`, {
      method: "DELETE",
    });
  }

  async saveDocumentState(conversationId: string, state: DocumentState) {
    if (state.source_id === null) return;
    await this.request<DocumentState>(
      `/api/conversations/${encodeURIComponent(conversationId)}/document-state`,
      { method: "PUT", body: JSON.stringify(state) },
    );
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const response = await fetch(`${this.baseUrl}${path}`, {
      ...init,
      headers: {
        Accept: "application/json",
        ...(init.body ? { "Content-Type": "application/json" } : {}),
        ...init.headers,
      },
    });
    if (!response.ok) {
      let problem: ProblemDetail = {};
      try {
        problem = (await response.json()) as ProblemDetail;
      } catch {
        // The HTTP status text remains a useful fallback for non-JSON failures.
      }
      throw new ApiError(
        problem.detail || problem.title || response.statusText || "Request failed",
        response.status,
      );
    }
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  }
}

export function createHttpApi() {
  return new HttpResearchApi();
}
