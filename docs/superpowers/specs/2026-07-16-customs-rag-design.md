# Australian Customs Legislation RAG Web Application Design

**Date:** 2026-07-16  
**Status:** Approved by the user's selection of option 1 (`codex exec --json`)
and subsequent explicit approval

## Objective

Build a reproducible, local-first research application over the downloaded
Customs Act 1901, Customs Tariff Act 1995, Customs Regulation 2015, and the
commenced but unincorporated 2026 tariff amendment. A user asks questions in a
persisted conversation on the left. The right pane continuously displays the
complete authorised PDF volume containing the selected citation and highlights
the relevant passage.

The normal runtime requires `uv` and an authenticated Codex CLI. It does not
require users to create or activate a virtual environment, run Node.js, or
provide a separate API key. Node.js is a development-only dependency; the
compiled React assets are committed and served by Python.

This is a single-user application for a trusted local machine or trusted remote
server. It has no authentication or multi-user isolation. It provides grounded
legal research, explicit source versions, and currency warnings; it does not
claim to provide legal advice.

## Selected architecture

The system has seven bounded components:

1. A deterministic DOCX parser produces provision-aware normalized JSONL.
2. A PDF aligner associates records with authorised PDF volumes, page hints,
   and stable source quotes.
3. A repository handles exact lookups and a local embedded Qdrant index handles
   hybrid dense-plus-BM25 retrieval.
4. A retrieval service validates queries, fuses results, and owns legislation
   currency warnings.
5. A Codex runner invokes `codex exec --json` for initial turns and
   `codex exec resume <SESSION_ID> --json` for follow-ups. It streams events and
   enforces a structured answer schema.
6. A FastAPI application exposes conversations, streaming turns, sources, PDF
   files, health checks, and the compiled frontend.
7. A React/TypeScript application renders persisted chat and a PDF.js reader.

The standalone CLI and read-only MCP tools remain supported so Codex can query
the corpus outside the web application. The web service retrieves sources
before invoking Codex rather than relying on an MCP tool call during every
answer. This makes source selection deterministic and testable while preserving
the same retrieval service as the CLI and MCP adapters.

## Inputs and generated artifacts

`corpus/manifest.json` is the authoritative input manifest. DOCX files provide
structured extraction text. Corresponding authorised PDFs are the documents
shown and cited to users.

Generated artifacts are:

- `corpus/normalized/provisions.jsonl`: canonical parsed records
- `corpus/normalized/ingestion-report.json`: counts, warnings, and checksums
- `corpus/normalized/pdf-alignment.jsonl`: record-to-PDF page and quote mapping
- `.customs-rag/qdrant/`: disposable embedded search index
- `.customs-rag/index-metadata.json`: models, checksum, count, and build time
- `.customs-rag/app.db`: conversations, messages, citations, and view state

Normalized JSONL files are durable intermediate representations. Qdrant can be
rebuilt from them. Runtime-generated normalized data, indexes, and databases are
excluded from Git. Source documents, manifests, compiled frontend assets,
evaluation cases, and lockfiles are committed.

## Normalized record model

Every record contains:

- `chunk_id`: deterministic title/provision/volume/child identifier
- `title`, `title_id`, `register_id`, and `compilation_number`
- `compilation_date`, `effective_from`, and nullable `effective_to`
- `volume`, `contents`, `source_docx`, `source_pdf`, and `source_url`
- `instrument_kind`: `act`, `regulation`, or `amending_act`
- `part`, `division`, `subdivision`, `schedule`, and `chapter`
- `provision`, `heading`, and `parent_provision`
- `record_kind`: `provision`, `tariff_item`, `definition`, or `endnote`
- `defined_terms`, `operative`, and `amendment_status`
- complete retrieval `text`, `chunk_index`, and `chunk_count`

The PDF alignment sidecar is keyed by `chunk_id` and contains `source_pdf`,
`pdf_page_start`, `pdf_page_end`, `highlight_quote`, and
`alignment_confidence`. Keeping alignment separate leaves provision records
deterministic when only the PDF extraction library or matching algorithm changes.

Dates use ISO `YYYY-MM-DD`. Date applicability is inclusive. Missing alignment
fields do not prevent retrieval; the UI reports the degraded citation and still
opens the correct PDF volume.

## DOCX parsing

The parser iterates paragraphs and tables in document-body order. It skips cover
pages and tables of contents, beginning after the long title or first operative
legislative heading.

Office of Parliamentary Counsel styles drive structure:

- `ActHead 2` through `ActHead 4` update Part, Division, Subdivision, Schedule,
  or Chapter hierarchy.
- `ActHead 5` starts a section or regulation record.
- `ItemHead` starts an amending item record.
- `Definition` contributes defined-term metadata and remains in source text.
- Subsections, paragraphs, penalties, notes, and tables remain in body order.

A tariff row whose first cell resembles a tariff heading or code becomes a
`tariff_item` record containing code, description, duty rate, Chapter, and table
heading. Other table rows attach to the current provision as de-duplicated
pipe-separated text. Endnote-only material is non-operative. The 2026 amending
Act is marked unincorporated.

Records longer than 6,000 characters split only at paragraph or table-row
boundaries. Exact provision lookup rejoins children in index order.

## PDF alignment and reader behavior

Alignment is computed during ingestion with PyMuPDF text extraction. For every
operative record, the aligner searches the corresponding PDF volume for a
normalized provision heading and a distinctive source excerpt. It records the
best page span, a short exact quote suitable for browser matching, and a
confidence score. It never modifies the authorised PDF.

The frontend uses PDF.js in continuous-scroll mode. The complete selected PDF
is opened as one document, while pages are rendered lazily for browser
performance. A citation click:

1. selects the cited volume;
2. navigates to `pdf_page_start`;
3. normalizes the PDF.js text layer and matches `highlight_quote`;
4. draws translucent rectangles over matching text items; and
5. keeps all other pages available above and below the cited page.

When exact browser matching fails, the reader highlights the page margin and
displays the provision label. When alignment is absent, it opens the authorised
PDF at page one and shows a clear mapping warning. Citation chips switch among
multiple instruments without changing the conversation.

## Hybrid retrieval

Each record is stored as one Qdrant point with named vectors:

- `dense`: `sentence-transformers/all-MiniLM-L6-v2` through FastEmbed
- `bm25`: `Qdrant/bm25` sparse vectors with IDF weighting

Search executes both paths, over-fetches, and fuses rankings with reciprocal
rank fusion. Filters cover title IDs, operative status, and effective dates.
Exact provision and defined-term requests use the JSONL repository instead of
approximate vector search. Default search returns eight hits; `top_k` is limited
to 1–25. Source text supplied to one Codex turn is capped at 40,000 characters;
records remain whole until the final record would cross the cap.

The server owns the embedded Qdrant path while running. Ingestion may run while
the server is active, but index rebuilds require the server to stop. `build`,
`index`, and `doctor` detect the live-owner marker and provide the exact stop and
retry command instead of risking concurrent embedded-database access.

Questions concerning the Customs Tariff Act on or after 2026-07-01 always warn
that compilation C98 must be read with amending Act C2026A00059. The warning is
included in retrieval results, the Codex prompt, the structured answer, and the
UI.

## Codex execution contract

The backend invokes the installed Codex executable directly. Initial turns use:

```text
codex exec --json --sandbox read-only --ignore-user-config
  --skip-git-repo-check --output-schema <answer-schema> <prompt>
```

Follow-ups use the persisted UUID:

```text
codex exec resume --json --ignore-user-config
  --output-schema <answer-schema> <session-id> <prompt>
```

The exact argument ordering is verified against the installed CLI during tests.
Authentication continues to come from the user's normal Codex login even when
user configuration is ignored.

Each prompt contains the question, conversation intent, retrieved records,
currency warnings, and strict instructions to use only supplied legislative
sources. Codex runs from an isolated empty working directory in a read-only
sandbox. The service does not expose arbitrary shell or file operations through
the web API.

`--json` stdout is parsed as JSONL. The runner captures `thread.started`, streams
status/item events and text deltas when the installed CLI emits them, and
persists the final session UUID. If a CLI version emits only a completed agent
message, the UI streams retrieval/status events and then delivers the complete
answer atomically. The final message must match a checked-in JSON Schema with:

- `answer_markdown`
- `citations[]`: `chunk_id`, `label`, `quote`, and optional explanatory note
- `warnings[]`
- `cannot_answer`: boolean

The backend rejects citations whose chunk IDs were not in supplied retrieval
context. It enriches valid citations with authoritative version and PDF mapping
metadata before storage and delivery.

Only one turn runs per conversation at a time. An SSE disconnect starts a
30-second grace period; reconnecting continues the stream and expiry cancels the
child process. Explicit cancellation is immediate. Another conversation may run
concurrently, subject to a configurable global process limit of two.

## Persistence

SQLite uses explicit migrations and foreign keys. Core tables are:

- `conversations`: ID, title, Codex session UUID, timestamps, and status
- `messages`: ID, conversation ID, role, Markdown content, structured payload,
  creation time, and failure state
- `citations`: message ID, ordering, chunk ID, quote, label, PDF path/pages, and
  warning state
- `turns`: conversation ID, state, child-process metadata, timestamps, and error
- `turn_events`: turn ID, monotonic event number, event type, and JSON payload
- `document_state`: conversation ID, selected PDF, page, zoom, and split ratio

Conversation creation, message persistence, and citation persistence are
transactional. A server restart preserves history and enables the next turn to
resume the correct Codex UUID. Users can create, rename, and delete
conversations; delete cascades through messages, citations, and view state.

## HTTP and streaming API

FastAPI exposes versioned routes:

- `GET /api/health`
- `GET/POST /api/conversations`
- `GET/PATCH/DELETE /api/conversations/{id}`
- `GET /api/conversations/{id}/messages`
- `PUT /api/conversations/{id}/document-state`
- `POST /api/conversations/{id}/turns`
- `GET /api/turns/{id}/events` as server-sent events
- `DELETE /api/turns/{id}` to cancel
- `GET /api/sources`
- `GET /api/chunks/{chunk_id}`
- `GET /api/pdfs/{source_id}` with byte-range support

Turn creation returns a turn ID immediately. SSE events have stable IDs and
types: `retrieval`, `status`, `delta`, `citation`, `warning`, `complete`, and
`error`. Reconnecting with `Last-Event-ID` replays persisted events for that
turn. API errors use a consistent JSON problem shape.

## React interface

The desktop layout uses a draggable 43/57 split:

- Left: conversation history, Markdown messages, citation chips, streaming
  state, warnings, and composer.
- Right: source selector, citation navigation, authorised PDF metadata, PDF.js
  toolbar, continuous document, and text highlights.

Clicking an inline or footer citation updates the right pane without losing
scroll position for other source volumes. The split ratio and document view are
persisted per conversation. The interface remains usable on a tablet by turning
the panes into Chat/PDF tabs. It is not optimized for phone-sized legal reading.

Accessibility requirements include keyboard-operable citation chips, visible
focus, labelled controls, screen-reader status announcements, non-color-only
warning states, and reduced-motion support.

## CLI and MCP

`customs-rag` provides:

- `ingest`, `index`, and `build`
- `search`, `get`, `find-term`, and `list-sources`
- `eval` and `doctor`
- `serve --host 127.0.0.1 --port 8000`

`customs-rag-mcp` exposes only:

- `search_customs_law`
- `get_provision`
- `find_defined_term`
- `get_chunk`
- `list_legislation_versions`

Machine output goes to stdout and diagnostics to stderr. `.codex/config.toml`
retains an opt-in project MCP registration that is disabled by default; direct
Codex research sessions enable it explicitly. `AGENTS.md` requires retrieval
before customs-law answers, full version citations, currency warnings, and a
legal-information disclaimer.

## Runtime and packaging

Python 3.11+ is managed by `uv`. `uv.lock` is committed. The React source uses
TypeScript, Vite, PDF.js, React Router, and a small Markdown renderer. A locked
`package-lock.json` is committed for development. `frontend/dist` is committed
so `uv run customs-rag serve` works without Node.js.

The README covers:

- prerequisites: Git, `uv`, Codex CLI, and Codex authentication
- clone, `uv sync --locked`, `uv run customs-rag build`, and serve commands
- local and trusted-remote binding guidance
- updating source legislation and rebuilding
- frontend development and asset rebuild commands
- troubleshooting Codex auth, model downloads, stale indexes, PDF alignment,
  Qdrant locking, and remote-browser access
- legal-information and legislation-currency limitations

The finished repository is pushed to
`git@github.com:johnsonjsyuen/australian-customs-rag.git` after all acceptance
checks pass.

## Error handling and safety

- Manifest, source, checksum, or zero-record failures leave prior outputs intact.
- Parser and PDF alignment warnings include the exact source and location.
- Index rebuilds cannot replace a working index until all points are inserted.
- Model-download failures preserve prior artifacts.
- Startup fails with actionable remediation when the corpus, index, SQLite
  migration, frontend build, or Codex executable is unavailable.
- Missing Codex authentication is distinguished from subprocess failure.
- Malformed JSONL, invalid structured output, hallucinated chunk IDs, timeout,
  cancellation, and nonzero exits become explicit failed messages and SSE
  errors; partial text is retained but not presented as a completed answer.
- PDF paths are resolved only from manifest-known source IDs; user-controlled
  filesystem paths are never served.
- Remote binding prints a warning that v1 has no authentication and must sit
  behind a trusted network or reverse proxy.

## Testing and acceptance

Development is test-driven. Routine tests inject fake embedders and a fake Codex
process and do not require downloads or credentials.

Coverage includes:

- body-order parsing, TOC exclusion, hierarchy, definitions, tariff rows,
  endnotes, amendments, splitting, and deterministic IDs
- inclusive dates, exact reconstruction, hybrid fusion, filters, warnings, and
  stale-index detection
- real-PDF provision/page alignment and fallback behavior
- Codex command construction, JSONL parsing, session persistence, schema
  validation, citation allow-listing, cancellation, and concurrency
- SQLite migrations, restart persistence, cascade delete, and view state
- API validation, byte ranges, SSE replay, failure states, and static serving
- React message streaming, Markdown, citation selection, PDF switching,
  highlighting/fallbacks, warnings, keyboard use, and responsive tabs
- CLI, MCP, doctor, and evaluation behavior

Final acceptance requires a complete real-corpus build plus these workflows:

1. Ask a direct Customs Act provision question, receive a grounded answer, click
   its citation, and see the complete correct PDF volume at a highlighted page.
2. Ask for a defined term and verify exact lookup appears among supplied sources.
3. Ask a tariff duty/classification question and see both C98 and the commenced
   C2026A00059 currency warning where applicable.
4. Ask a cross-instrument question and switch between Act and Regulation PDFs
   using answer citations.
5. Restart the server, reopen a conversation, preserve its messages and PDF
   state, and complete a follow-up through the stored Codex session UUID.
6. Run `doctor`, retrieval smoke evaluation, Python tests, static checks,
   frontend tests, production build, and browser end-to-end tests successfully.

At least one workflow invokes the installed authenticated Codex CLI end to end.
Deterministic fake-Codex workflows cover all other answer and UI branches.

## Non-goals

- Legal advice or autonomous legal conclusions
- Automatic consolidation of the unincorporated amendment into compilation C98
- OCR of image-only legislation
- Authentication, public internet exposure, or multi-user concurrency
- Historical-version crawling beyond the checked-in manifest
- Editing legislation or arbitrary file/shell access through the web interface
- A native mobile application
