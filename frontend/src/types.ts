export type ConversationStatus = "idle" | "running" | "failed";
export type TurnState = "running" | "completed" | "failed" | "cancelled";
export type MessageRole = "user" | "assistant";

export interface Conversation {
  id: string;
  title: string;
  codex_session_id: string | null;
  status: ConversationStatus;
  created_at: string;
  updated_at: string;
  last_turn_id: string | null;
  last_as_of: string | null;
}

export interface EnrichedCitation {
  chunk_id: string;
  label: string;
  quote: string;
  note: string | null;
  title: string;
  title_id: string;
  register_id: string;
  compilation_number: string | null;
  effective_from: string;
  effective_to: string | null;
  source_id: string;
  source_pdf: string;
  pdf_page_start: number | null;
  pdf_page_end: number | null;
  highlight_quote: string | null;
}

export interface StructuredPayload {
  answer_markdown?: string;
  warnings?: string[];
  cannot_answer?: boolean;
  error?: string;
  research_date?: string;
  [key: string]: unknown;
}

export interface Message {
  id: string;
  conversation_id: string;
  turn_id: string | null;
  role: MessageRole;
  content: string;
  structured_payload: StructuredPayload | null;
  failed: boolean;
  created_at: string;
  citations: EnrichedCitation[];
}

export interface Turn {
  id: string;
  conversation_id: string;
  state: TurnState;
  child_pid: number | null;
  error: string | null;
  as_of: string;
  created_at: string;
  updated_at: string;
}

export interface SourceVersion {
  source_id: string;
  title: string;
  title_id: string;
  register_id: string;
  compilation_number: string | null;
  compilation_date: string | null;
  effective_from: string;
  effective_to: string | null;
  volume: number;
  contents: string | null;
  source_docx: string;
  source_pdf: string;
  source_url: string;
  docx_url: string | null;
  pdf_url: string | null;
  unincorporated_amendment_register_ids: string[];
  instrument_kind: "act" | "regulation" | "amending_act";
  amendment_status: "incorporated" | "unincorporated" | "not_applicable";
}

export interface DocumentState {
  source_id: string | null;
  page: number;
  zoom: number;
  split_ratio: number;
}

export type TurnEventType =
  | "retrieval"
  | "status"
  | "delta"
  | "citation"
  | "warning"
  | "complete"
  | "error"
  | "cancelled";

export interface TurnEvent {
  id: string;
  type: TurnEventType;
  data: Record<string, unknown>;
}

export interface TurnHandlers {
  onEvent(event: TurnEvent): void;
  onDisconnect(error: Error): void;
}

export interface ResearchApi {
  listConversations(): Promise<Conversation[]>;
  createConversation(title: string): Promise<Conversation>;
  renameConversation(conversationId: string, title: string): Promise<Conversation>;
  deleteConversation(conversationId: string): Promise<void>;
  listMessages(conversationId: string): Promise<Message[]>;
  listSources(): Promise<SourceVersion[]>;
  getDocumentState(conversationId: string): Promise<DocumentState | null>;
  createTurn(conversationId: string, question: string, asOf: string): Promise<Turn>;
  subscribe(turnId: string, handlers: TurnHandlers): () => void;
  cancelTurn(turnId: string): Promise<void>;
  saveDocumentState(conversationId: string, state: DocumentState): Promise<void>;
}

export interface PdfTextItemBox {
  text: string;
  breakAfter?: boolean;
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface PdfRenderedPage {
  width: number;
  height: number;
  items: PdfTextItemBox[];
}

export interface PdfDocumentAdapter {
  sourceId: string;
  numPages: number;
  renderPage(
    page: number,
    canvas: HTMLCanvasElement,
    textLayer: HTMLElement,
    scale: number,
    signal?: AbortSignal,
  ): Promise<PdfRenderedPage>;
  destroy(): Promise<void> | void;
}

export type PdfDocumentLoader = (
  sourceId: string,
  url: string,
) => Promise<PdfDocumentAdapter>;
