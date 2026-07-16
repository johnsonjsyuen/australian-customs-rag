# Australian Customs RAG Web Application Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build and verify a local-first customs-law research web service with provision-aware hybrid retrieval, persisted Codex CLI conversations, and citation-driven highlighting in complete authorised PDFs.

**Architecture:** DOCX ingestion writes immutable provision JSONL and a keyed PDF-alignment sidecar, while embedded Qdrant supplies disposable hybrid search. A retrieval service feeds bounded, allow-listed context to a read-only `codex exec --json` runner; FastAPI persists turns in SQLite and streams events to a compiled React/PDF.js interface.

**Tech Stack:** Python 3.11+, uv, Pydantic 2, python-docx, PyMuPDF, Qdrant/FastEmbed, Typer, FastMCP, FastAPI, SQLite, React 19, TypeScript, Vite, PDF.js, Vitest, Playwright, pytest, Ruff, mypy

---

## File map

### Core package

- `pyproject.toml`, `uv.lock`: Python package, locked dependencies, scripts, checks
- `src/customs_rag/models.py`: source, provision, alignment, retrieval, answer models
- `src/customs_rag/settings.py`: repository-relative runtime paths and limits
- `src/customs_rag/docx_parser.py`: OPC-style body-order parsing
- `src/customs_rag/pdf_aligner.py`: provision-to-authorised-PDF matching
- `src/customs_rag/ingest.py`: manifest validation and atomic normalized artifacts
- `src/customs_rag/repository.py`: exact record/alignment/source lookups
- `src/customs_rag/index.py`: local Qdrant dense/BM25 collection adapter
- `src/customs_rag/service.py`: query validation, fusion, context, currency warnings

### Service and adapters

- `src/customs_rag/database.py`: SQLite migration and transactional repositories
- `src/customs_rag/codex_runner.py`: command construction, JSONL parsing, cancellation
- `src/customs_rag/resources/answer.schema.json`: allow-listed Codex final answer
- `src/customs_rag/api.py`: FastAPI routes, SSE, PDF/static serving
- `src/customs_rag/cli.py`: build, retrieval, doctor, eval, and serve commands
- `src/customs_rag/mcp_server.py`: exactly five read-only MCP tools
- `.codex/config.toml`, `AGENTS.md`: direct-Codex retrieval registration/instructions

### Frontend and acceptance

- `frontend/`: React/Vite source, unit tests, Playwright tests, committed `dist/`
- `eval/smoke.jsonl`: real-corpus retrieval expectations
- `scripts/real_workflow.py`: authenticated Codex smoke workflow
- `README.md`: install, operation, development, deployment, and limitations

All shell commands below are run from the feature worktree and must retain the
repository rule that prefixes commands with `rtk`.

### Task 1: Package foundation, models, and settings

**Files:**
- Create: `pyproject.toml`
- Create: `uv.lock`
- Create: `src/customs_rag/__init__.py`
- Create: `src/customs_rag/models.py`
- Create: `src/customs_rag/settings.py`
- Create: `tests/test_models.py`

- [ ] **Step 1: Write failing model and path tests**

```python
from datetime import date
from pathlib import Path

import pytest

from customs_rag.models import ProvisionRecord
from customs_rag.settings import Settings


def test_record_id_text_dates_and_round_trip(tmp_path: Path) -> None:
    record = ProvisionRecord.from_text(
        title="Customs Act 1901",
        title_id="C1901A00006",
        register_id="C2026C00161",
        volume=1,
        provision="71AAAI",
        heading="Authority to deal",
        source_text="The Collector may grant an authority to deal with the goods.",
        effective_from=date(2026, 3, 28),
    )
    assert record.chunk_id == "C1901A00006:71aaai:v1:c1"
    assert record.text.startswith("Customs Act 1901 — section 71AAAI")
    assert record.applies_on(date(2026, 3, 28))
    assert ProvisionRecord.model_validate_json(record.model_dump_json()) == record
    settings = Settings.from_root(tmp_path)
    assert settings.normalized_path == tmp_path / "corpus/normalized/provisions.jsonl"


def test_record_rejects_inverted_dates() -> None:
    with pytest.raises(ValueError, match="effective_to"):
        ProvisionRecord.from_text(
            title="Customs Act 1901", title_id="C1901A00006",
            register_id="C2026C00161", volume=1, provision="1",
            heading="Short title", source_text="Text",
            effective_from=date(2026, 3, 28), effective_to=date(2026, 3, 27),
        )
```

- [ ] **Step 2: Run the focused test and verify RED**

Run: `rtk uv run pytest tests/test_models.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'customs_rag'`.

- [ ] **Step 3: Add package metadata and the complete contracts**

Use a `src` layout and declare runtime dependencies for Pydantic, python-docx,
lxml, PyMuPDF, `qdrant-client[fastembed]`, Typer, MCP, FastAPI, Uvicorn, and
HTTPX; add pytest, pytest-asyncio, Ruff, and mypy to a `dev` dependency group.
Configure these scripts:

```toml
[project.scripts]
customs-rag = "customs_rag.cli:app"
customs-rag-mcp = "customs_rag.mcp_server:main"
```

Define literal types and models with these stable fields:

```python
InstrumentKind = Literal["act", "regulation", "amending_act"]
RecordKind = Literal["provision", "tariff_item", "definition", "endnote"]
AmendmentStatus = Literal["incorporated", "unincorporated", "not_applicable"]

class ProvisionRecord(BaseModel):
    chunk_id: str
    title: str
    title_id: str
    register_id: str
    compilation_number: str | None = None
    compilation_date: date | None = None
    effective_from: date
    effective_to: date | None = None
    volume: int
    contents: str | None = None
    source_docx: str | None = None
    source_pdf: str | None = None
    source_url: str | None = None
    instrument_kind: InstrumentKind = "act"
    part: str | None = None
    division: str | None = None
    subdivision: str | None = None
    schedule: str | None = None
    chapter: str | None = None
    provision: str
    heading: str
    parent_provision: str | None = None
    record_kind: RecordKind = "provision"
    defined_terms: list[str] = Field(default_factory=list)
    operative: bool = True
    amendment_status: AmendmentStatus = "not_applicable"
    text: str
    chunk_index: int = 1
    chunk_count: int = 1

class PdfAlignment(BaseModel):
    chunk_id: str
    source_pdf: str
    pdf_page_start: int | None
    pdf_page_end: int | None
    highlight_quote: str | None
    alignment_confidence: float = Field(ge=0, le=1)
```

Also define `SourceVersion` with stable `source_id`, title/version, volume,
contents, paths, URLs, dates, and instrument/amendment status; `SearchHit` with
`record`, optional `alignment`, and score; and `SearchResponse` with query, hits,
and warnings. Define `IngestionWarning`, `IngestionReport`, `IndexMetadata`,
`AnswerCitation`, `EnrichedCitation`, `StructuredAnswer`, and `PromptContext`.
`PromptContext` contains rendered context text, the exact allowed chunk-ID set,
and warnings; `EnrichedCitation` adds title/register/effective metadata plus
source ID, PDF pages, and highlight quote to an allow-listed `AnswerCitation`.
`ProvisionRecord.from_text` builds the deterministic ID and retrieval prefix;
a model validator rejects `effective_to < effective_from`; `applies_on` is
inclusive.

Implement immutable `Settings.from_root(root.resolve())` with manifest,
normalized, alignment, report, Qdrant, index metadata, SQLite, frontend, and
answer-schema paths plus collection/model names, context limit 40,000, and
Codex concurrency 2.

- [ ] **Step 4: Lock dependencies and verify GREEN**

Run: `rtk uv lock`
Expected: creates `uv.lock` without resolution errors.
Run: `rtk uv run pytest tests/test_models.py -q`
Expected: PASS.
Run: `rtk uv run ruff check src tests`
Expected: PASS.

- [ ] **Step 5: Commit Task 1**

```bash
rtk git add pyproject.toml uv.lock src/customs_rag tests/test_models.py
rtk git commit -m "feat: define customs RAG package contracts"
```

### Task 2: Provision-aware DOCX parser

**Files:**
- Create: `src/customs_rag/docx_parser.py`
- Create: `tests/conftest.py`
- Create: `tests/test_docx_parser.py`

- [ ] **Step 1: Write synthetic DOCX tests before parser code**

Build fixtures with `python-docx` containing cover/TOC text, `LongT`,
`ActHead 2`, `ActHead 3`, `ActHead 5`, `Definition`, subsection paragraphs,
`ItemHead`, endnotes, merged cells, and a tariff table. Assert:

```python
def test_parser_preserves_legislative_structure(legislation_docx, source_version):
    records = DocxParser(max_chars=6_000).parse(legislation_docx, source_version)
    assert [record.provision for record in records[:2]] == ["1", "4"]
    assert "Contents entry" not in " ".join(record.text for record in records)
    assert records[1].part == "Part I—Introductory"
    assert records[1].defined_terms == ["Airport"]


def test_parser_emits_tariff_item(tariff_docx, tariff_source):
    records = DocxParser(max_chars=6_000).parse(tariff_docx, tariff_source)
    item = next(record for record in records if record.record_kind == "tariff_item")
    assert item.provision == "0101.21.00"
    assert "Pure-bred breeding animals" in item.text
    assert "Free" in item.text
```

Add separate assertions for `ItemHead`, non-operative endnotes, merged-cell
de-duplication, paragraph-boundary splitting, and stable child IDs.

- [ ] **Step 2: Verify RED**

Run: `rtk uv run pytest tests/test_docx_parser.py -q`
Expected: FAIL because `customs_rag.docx_parser` is missing.

- [ ] **Step 3: Implement document-order parsing**

Define:

```python
PROVISION_HEADING = re.compile(
    r"^(?P<id>[0-9]+[A-Z]*(?:\.[0-9A-Z]+)*)\s+(?P<title>.+)$"
)
TARIFF_CODE = re.compile(r"^[0-9]{4}(?:\.[0-9A-Z]{1,4}){0,3}$")

class DocxParser:
    def __init__(self, max_chars: int = 6_000) -> None:
        self.max_chars = max_chars

    def parse(self, path: Path, source: SourceVersion) -> list[ProvisionRecord]:
        document = Document(path)
        elements = list(iter_body_content(document))
        return self._parse_elements(elements, source)
```

Use `Document.iter_inner_content()` when present and an XML body iterator
fallback. Maintain hierarchy state. Start after `LongT` or the first non-TOC
legislative heading; flush on new `ActHead 5`/`ItemHead`; extract the first term
before `means`, `includes`, or `has the same meaning`; convert tariff-code rows
to records; attach other rows to the current record. Split only accumulated
paragraph/row units and re-render the prefix for every child.

- [ ] **Step 4: Verify parser behavior and checks**

Run: `rtk uv run pytest tests/test_docx_parser.py -q`
Expected: PASS.
Run: `rtk uv run ruff check src tests`
Expected: PASS.

- [ ] **Step 5: Commit Task 2**

```bash
rtk git add src/customs_rag/docx_parser.py tests/conftest.py tests/test_docx_parser.py
rtk git commit -m "feat: parse customs legislation by provision"
```

### Task 3: Authorised-PDF alignment sidecar

**Files:**
- Create: `src/customs_rag/pdf_aligner.py`
- Create: `tests/test_pdf_aligner.py`

- [ ] **Step 1: Write alignment and fallback tests**

Generate a two-page temporary PDF with PyMuPDF and assert one-based pages,
quote stability, confidence, and missing-match behavior:

```python
def test_aligner_finds_provision_page_and_quote(sample_pdf, provision_record):
    alignment = PdfAligner().align(provision_record, sample_pdf)
    assert alignment.chunk_id == provision_record.chunk_id
    assert alignment.pdf_page_start == 2
    assert alignment.pdf_page_end == 2
    assert "Collector may grant an authority" in alignment.highlight_quote
    assert alignment.alignment_confidence >= 0.8


def test_aligner_returns_explicit_unmapped_record(blank_pdf, provision_record):
    alignment = PdfAligner().align(provision_record, blank_pdf)
    assert alignment.pdf_page_start is None
    assert alignment.highlight_quote is None
    assert alignment.alignment_confidence == 0
```

- [ ] **Step 2: Verify RED**

Run: `rtk uv run pytest tests/test_pdf_aligner.py -q`
Expected: FAIL because `PdfAligner` is missing.

- [ ] **Step 3: Implement deterministic normalized matching**

```python
class PdfAligner:
    def __init__(self, excerpt_chars: int = 180) -> None:
        self.excerpt_chars = excerpt_chars

    def align(self, record: ProvisionRecord, pdf_path: Path) -> PdfAlignment:
        pages = extract_pdf_pages(pdf_path)
        heading = normalize_pdf_text(f"{record.provision} {record.heading}")
        excerpt = choose_distinctive_excerpt(record.text, self.excerpt_chars)
        candidate = rank_pages(pages, heading, normalize_pdf_text(excerpt))
        return candidate.to_alignment(record.chunk_id, str(pdf_path), excerpt)
```

Normalize Unicode dashes, non-breaking spaces, repeated whitespace, and soft
hyphens. Rank exact heading+excerpt, heading-only, then excerpt-only matches;
map PyMuPDF zero-based indexes to one-based PDF.js pages. For split children,
permit the heading match on the first child and excerpt match on later pages.
Never emit a quote not present after normalization in the selected page span.

- [ ] **Step 4: Verify GREEN**

Run: `rtk uv run pytest tests/test_pdf_aligner.py -q`
Expected: PASS.
Run: `rtk uv run ruff check src tests`
Expected: PASS.

- [ ] **Step 5: Commit Task 3**

```bash
rtk git add src/customs_rag/pdf_aligner.py tests/test_pdf_aligner.py
rtk git commit -m "feat: align provisions to authorised PDFs"
```

### Task 4: Atomic ingestion and exact repository

**Files:**
- Create: `src/customs_rag/ingest.py`
- Create: `src/customs_rag/repository.py`
- Create: `tests/test_ingest.py`
- Create: `tests/test_repository.py`

- [ ] **Step 1: Write manifest, atomicity, and exact-lookup tests**

Use temporary manifest/DOCX/PDF fixtures. Assert sorted output, SHA-256 report,
alignment sidecar, all-or-nothing replacement, and inclusive exact lookups:

```python
def test_ingest_writes_sorted_records_alignments_and_checksums(tmp_corpus):
    report = ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())
    records = read_jsonl(tmp_corpus.settings.normalized_path, ProvisionRecord)
    alignments = read_jsonl(tmp_corpus.settings.alignment_path, PdfAlignment)
    assert [record.chunk_id for record in records] == sorted(r.chunk_id for r in records)
    assert {item.chunk_id for item in alignments} == {item.chunk_id for item in records}
    assert report.input_checksums[tmp_corpus.docx_relative].startswith("sha256:")


def test_repository_rejoins_children_and_filters_date(repository):
    record = repository.get_provision("C1901A00006", "71AAAI", date(2026, 3, 28))
    assert record is not None
    assert record.chunk_count == 2
    assert "first body" in record.text and "second body" in record.text
    assert repository.get_provision("C1901A00006", "71AAAI", date(2026, 3, 27)) is None
```

Also test missing files, malformed manifest, zero operative records, a parser
exception leaving prior files byte-identical, defined-term lookup, chunk lookup,
source listing, and manifest path traversal rejection.

- [ ] **Step 2: Verify RED**

Run: `rtk uv run pytest tests/test_ingest.py tests/test_repository.py -q`
Expected: FAIL because ingestion/repository modules are missing.

- [ ] **Step 3: Implement validated atomic artifacts and in-memory maps**

Define:

```python
def ingest_manifest(
    settings: Settings,
    parser: DocxParser,
    aligner: PdfAligner,
) -> IngestionReport:
    """Validate all inputs, parse and align all volumes, then atomically replace outputs."""

class CorpusRepository:
    def __init__(self, records: list[ProvisionRecord],
                 alignments: list[PdfAlignment]) -> None:
        self.records = records
        self._chunks = {record.chunk_id: record for record in records}
        self._alignments = {item.chunk_id: item for item in alignments}

    @classmethod
    def load(cls, records_path: Path, alignment_path: Path) -> "CorpusRepository":
        return cls(load_records(records_path), load_alignments(alignment_path))

    def get_chunk(self, chunk_id: str) -> ProvisionRecord | None:
        return self._chunks.get(chunk_id)

    def alignment_for(self, chunk_id: str) -> PdfAlignment | None:
        return self._alignments.get(chunk_id)

    def get_provision(self, title_id: str, provision: str,
                      as_of: date | None) -> ProvisionRecord | None:
        children = [record for record in self.records
                    if record.title_id == title_id
                    and record.provision.casefold() == provision.casefold()
                    and (as_of is None or record.applies_on(as_of))]
        return join_provision_children(children) if children else None

    def find_defined_term(self, term: str, title_id: str | None,
                          as_of: date | None) -> list[ProvisionRecord]:
        key = term.casefold().strip()
        return [record for record in self.records
                if any(item.casefold() == key for item in record.defined_terms)
                and (title_id is None or record.title_id == title_id)
                and (as_of is None or record.applies_on(as_of))]
```

Add `list_sources` by de-duplicating the `SourceVersion` projection of records by
register ID and volume. Back repeated lookups with dictionaries keyed by chunk
ID, normalized title/provision, and case-folded defined term. Write each
JSONL/report to a temp file in its destination directory, `fsync`, then
`os.replace` only after every source succeeds. Resolve all manifest paths beneath
`corpus/` before opening.

- [ ] **Step 4: Verify GREEN and type safety**

Run: `rtk uv run pytest tests/test_ingest.py tests/test_repository.py -q`
Expected: PASS.
Run: `rtk uv run mypy src/customs_rag`
Expected: PASS.

- [ ] **Step 5: Commit Task 4**

```bash
rtk git add src/customs_rag/ingest.py src/customs_rag/repository.py tests/test_ingest.py tests/test_repository.py
rtk git commit -m "feat: ingest and query normalized legislation"
```

### Task 5: Hybrid index and retrieval service

**Files:**
- Create: `src/customs_rag/index.py`
- Create: `src/customs_rag/service.py`
- Create: `tests/test_index.py`
- Create: `tests/test_service.py`

- [ ] **Step 1: Write adapter-level fusion and service tests**

Inject a fake hybrid store so routine tests do not download models:

```python
def test_service_fuses_and_enriches_hits(fake_store, repository):
    service = RetrievalService(repository, fake_store)
    response = service.search("authority to deal", top_k=2)
    assert [hit.record.provision for hit in response.hits] == ["71AAAI", "71AAA"]
    assert response.hits[0].alignment.pdf_page_start == 2


def test_tariff_query_emits_commenced_amendment_warning(fake_store, repository):
    service = RetrievalService(repository, fake_store)
    response = service.search(
        "rate of duty for petrol", title_ids=["C2004A04997"],
        as_of=date(2026, 7, 1),
    )
    assert any("C2026A00059" in warning for warning in response.warnings)
```

Test empty query, `top_k` outside 1–25, title/date/operative filters, reciprocal
rank fusion with overlapping/non-overlapping lists, context cap preserving whole
records, stale index metadata, and an injected embedding failure leaving the
previous active collection and metadata byte-identical.

- [ ] **Step 2: Verify RED**

Run: `rtk uv run pytest tests/test_index.py tests/test_service.py -q`
Expected: FAIL because index/service modules are missing.

- [ ] **Step 3: Implement the store boundary and retrieval rules**

```python
@dataclass(frozen=True)
class SearchFilters:
    title_ids: list[str] | None
    as_of: date | None
    operative_only: bool

@dataclass(frozen=True)
class RankedChunk:
    chunk_id: str
    score: float

class HybridStore(Protocol):
    def build(self, records: Sequence[ProvisionRecord],
              metadata: IndexMetadata) -> None:
        raise NotImplementedError

    def search(self, query: str, filters: SearchFilters,
               limit: int) -> list[RankedChunk]:
        raise NotImplementedError

class RetrievalService:
    def __init__(self, repository: CorpusRepository, store: HybridStore) -> None:
        self.repository = repository
        self.store = store

    def search(self, query: str, title_ids: list[str] | None = None,
               as_of: date | None = None, top_k: int = 8,
               operative_only: bool = True) -> SearchResponse:
        if not query.strip():
            raise ValueError("query must not be empty")
        if not 1 <= top_k <= 25:
            raise ValueError("top_k must be between 1 and 25")
        filters = SearchFilters(title_ids=title_ids, as_of=as_of,
                                operative_only=operative_only)
        ranked = self.store.search(query, filters, limit=min(100, top_k * 4))
        hits = [enrich_ranked_chunk(item, self.repository)
                for item in ranked[:top_k]]
        warnings = tariff_currency_warnings(query, title_ids, as_of, hits)
        return SearchResponse(query=query, hits=hits, warnings=warnings)
```

Add concrete `QdrantHybridStore.build/search`, exact `get_provision` and
`find_defined_term` service wrappers, and `build_context` that appends complete
hit texts until the next hit would exceed the cap. Qdrant uses named `dense` and
`bm25` vectors and RRF query fusion, stores the complete record as payload, and
builds into a uniquely named replacement collection. Insert and verify every
point before switching the stable collection alias; delete the prior collection
only after the alias switch and metadata atomic rename succeed. Use a live-owner
marker containing PID and start time; reject index/build if the owner is alive.
Validate normalized checksum before search.

- [ ] **Step 4: Verify GREEN**

Run: `rtk uv run pytest tests/test_index.py tests/test_service.py -q`
Expected: PASS.
Run: `rtk uv run ruff check src tests`
Expected: PASS.

- [ ] **Step 5: Commit Task 5**

```bash
rtk git add src/customs_rag/index.py src/customs_rag/service.py tests/test_index.py tests/test_service.py
rtk git commit -m "feat: add hybrid customs-law retrieval"
```

### Task 6: SQLite migrations and persisted conversations

**Files:**
- Create: `src/customs_rag/database.py`
- Create: `tests/test_database.py`

- [ ] **Step 1: Write restart, transaction, and cascade tests**

```python
def test_conversation_and_view_state_survive_restart(tmp_path):
    first = Database(tmp_path / "app.db")
    first.migrate()
    conversation = first.create_conversation("Import valuation")
    first.set_codex_session(conversation.id, "018f-session")
    first.save_document_state(conversation.id, "customs-act-v3", 412, 1.25, 0.43)
    first.close()

    second = Database(tmp_path / "app.db")
    second.migrate()
    loaded = second.get_conversation(conversation.id)
    assert loaded.codex_session_id == "018f-session"
    assert second.get_document_state(conversation.id).page == 412


def test_delete_conversation_cascades(database):
    conversation = seed_completed_turn(database)
    database.delete_conversation(conversation.id)
    assert database.list_messages(conversation.id) == []
    assert database.list_turn_events(conversation.last_turn_id, after=0) == []
```

Test migration idempotency, one-active-turn constraint, monotonic event numbers,
failed-message persistence, citation ordering, rollback on invalid citation, and
rename.

- [ ] **Step 2: Verify RED**

Run: `rtk uv run pytest tests/test_database.py -q`
Expected: FAIL because `customs_rag.database` is missing.

- [ ] **Step 3: Implement explicit SQLite migrations and repositories**

Create schema version 1 with `conversations`, `messages`, `citations`, `turns`,
`turn_events`, and `document_state`; enable WAL and foreign keys. The migration
must include this concurrency invariant:

```sql
CREATE UNIQUE INDEX one_running_turn_per_conversation
ON turns(conversation_id) WHERE state = 'running';

CREATE UNIQUE INDEX ordered_turn_events
ON turn_events(turn_id, event_number);
```

Define frozen row dataclasses. Implement parameterized, explicitly transactional
methods named `migrate`, `create_conversation`, `list_conversations`,
`get_conversation`, `rename_conversation`, `delete_conversation`,
`start_turn`, `append_turn_event`, `list_turn_events`, `complete_turn`,
`fail_turn`, `cancel_turn`, `list_messages`, `save_document_state`, and
`get_document_state`. UUIDs are application-generated. `append_turn_event`
allocates `MAX(event_number)+1` inside `BEGIN IMMEDIATE`; `complete_turn` writes
the assistant message, ordered citations, session UUID, terminal turn state, and
complete event in one transaction.

- [ ] **Step 4: Verify GREEN**

Run: `rtk uv run pytest tests/test_database.py -q`
Expected: PASS.
Run: `rtk uv run mypy src/customs_rag`
Expected: PASS.

- [ ] **Step 5: Commit Task 6**

```bash
rtk git add src/customs_rag/database.py tests/test_database.py
rtk git commit -m "feat: persist research conversations in SQLite"
```

### Task 7: Constrained Codex JSONL runner

**Files:**
- Create: `src/customs_rag/codex_runner.py`
- Create: `src/customs_rag/resources/answer.schema.json`
- Create: `tests/test_codex_runner.py`

- [ ] **Step 1: Write command, event, schema, and cancellation tests**

Use an injected async process factory whose stdout emits real Codex-shaped
JSONL fixtures:

```python
@pytest.mark.asyncio
async def test_initial_turn_captures_session_and_valid_answer(fake_process, settings):
    runner = CodexRunner(settings, process_factory=fake_process.factory)
    events = [event async for event in runner.run(
        "What is section 71AAAI?", prompt_context(), None
    )]
    assert fake_process.argv[:4] == ["codex", "exec", "--json", "--sandbox"]
    assert "read-only" in fake_process.argv
    complete = next(event for event in events if event.type == "complete")
    assert complete.payload["session_id"] == "0190-thread"
    assert complete.payload["answer"]["citations"][0]["chunk_id"] == "C1901A00006:71aaai:v1:c1"


@pytest.mark.asyncio
async def test_follow_up_resumes_explicit_session(fake_process, settings):
    runner = CodexRunner(settings, process_factory=fake_process.factory)
    _ = [event async for event in runner.run(
        "What about subsection 2?", prompt_context(), "0190-thread"
    )]
    assert fake_process.argv[:4] == ["codex", "exec", "resume", "--json"]
    assert "0190-thread" in fake_process.argv
```

Test malformed JSONL, nonzero exit, missing `thread.started`, invalid final
schema, citation outside the supplied allow-list, timeout, semaphore limit, and
SIGTERM/SIGKILL cancellation escalation.

- [ ] **Step 2: Verify RED**

Run: `rtk uv run pytest tests/test_codex_runner.py -q`
Expected: FAIL because the runner/schema are missing.

- [ ] **Step 3: Implement the exact execution and event contract**

The checked-in schema requires `answer_markdown`, `citations`, `warnings`, and
`cannot_answer`, with `additionalProperties: false`. Define:

```python
class RunnerEvent(BaseModel):
    type: Literal["status", "delta", "complete"]
    payload: dict[str, object]

def build_codex_argv(schema: Path, prompt: str,
                     session_id: str | None) -> list[str]:
    if session_id is None:
        return [
            "codex", "exec", "--json", "--sandbox", "read-only",
            "--ignore-user-config", "--skip-git-repo-check",
            "--output-schema", str(schema), prompt,
        ]
    return [
        "codex", "exec", "resume", "--json", "--ignore-user-config",
        "--output-schema", str(schema), session_id, prompt,
    ]
```

Initial argv is `codex exec --json --sandbox read-only --ignore-user-config
--skip-git-repo-check --output-schema PATH PROMPT`; resume argv is `codex exec
resume --json --ignore-user-config --output-schema PATH SESSION PROMPT`. Run in
a new temporary empty directory. Parse line-by-line without mixing stderr;
capture `thread.started`; extract the final `agent_message`; validate it as JSON
and `StructuredAnswer`; reject any citation not in `PromptContext.chunk_ids`.
Implement `CodexRunner.run(question, context, session_id)` as an async iterator
of `RunnerEvent` and `CodexRunner.cancel(run_id)` as the only process-control
surface. Permit at most two child processes. On cancel send terminate, wait five
seconds, then kill.

- [ ] **Step 4: Verify GREEN and installed CLI syntax**

Run: `rtk uv run pytest tests/test_codex_runner.py -q`
Expected: PASS.
Run: `rtk codex exec --help`
Expected: lists `--json`, `--sandbox`, `--ignore-user-config`, and
`--output-schema`.
Run: `rtk codex exec resume --help`
Expected: lists session ID, `--json`, `--ignore-user-config`, and
`--output-schema`.

- [ ] **Step 5: Commit Task 7**

```bash
rtk git add src/customs_rag/codex_runner.py src/customs_rag/resources tests/test_codex_runner.py
rtk git commit -m "feat: stream constrained Codex research turns"
```

### Task 8: FastAPI conversations, SSE, PDF ranges, and static app

**Files:**
- Create: `src/customs_rag/api.py`
- Create: `tests/test_api.py`

- [ ] **Step 1: Write API workflow and security tests**

Use dependency overrides with a seeded repository, fake retrieval service, fake
runner, temporary SQLite, and tiny PDF/static fixtures:

```python
def test_conversation_turn_stream_and_replay(client):
    conversation = client.post("/api/conversations", json={"title": "Valuation"}).json()
    turn = client.post(
        f"/api/conversations/{conversation['id']}/turns",
        json={"question": "When may transaction value be rejected?"},
    ).json()
    events = read_sse(client, f"/api/turns/{turn['id']}/events")
    assert [event.event for event in events][-1] == "complete"
    replay = read_sse(client, f"/api/turns/{turn['id']}/events", last_event_id="2")
    assert all(int(event.id) > 2 for event in replay)


def test_pdf_route_supports_ranges_and_rejects_unknown_paths(client):
    response = client.get("/api/pdfs/customs-act-v1", headers={"Range": "bytes=0-3"})
    assert response.status_code == 206
    assert response.headers["content-range"].startswith("bytes 0-3/")
    assert client.get("/api/pdfs/../../etc/passwd").status_code == 404
```

Test health degradation, list/get/rename/delete conversations, active-turn 409,
document-state update, chunk/source routes, cancellation, 30-second disconnect
grace through an injected clock, consistent problem JSON, SPA fallback, and
non-loopback no-auth warning.

- [ ] **Step 2: Verify RED**

Run: `rtk uv run pytest tests/test_api.py -q`
Expected: FAIL because `customs_rag.api` is missing.

- [ ] **Step 3: Implement an application factory and turn supervisor**

```python
def create_app(
    settings: Settings,
    database: Database | None = None,
    retrieval: RetrievalService | None = None,
    runner: CodexRunner | None = None,
) -> FastAPI:
    app = FastAPI(title="Australian Customs RAG", version="1")
    app.state.turn_supervisor = TurnSupervisor(database, retrieval, runner)
    register_api_routes(app, settings)
    mount_frontend(app, settings.frontend_dist_path)
    return app
```

`POST turns` transactionally saves the user message/turn and schedules one
supervised task. Retrieval emits/persists `retrieval` and `warning`; runner
events become `status`/`delta`; valid final output is enriched from the
repository and committed before `complete`. SSE reads persisted event numbers,
waits on an `asyncio.Condition`, emits heartbeat comments, and honors
`Last-Event-ID`. PDF IDs come only from manifest-derived source maps; implement
single-range 206/416 semantics. Mount `/assets` and return `index.html` only for
non-API routes.

- [ ] **Step 4: Verify GREEN**

Run: `rtk uv run pytest tests/test_api.py -q`
Expected: PASS.
Run: `rtk uv run ruff check src tests`
Expected: PASS.

- [ ] **Step 5: Commit Task 8**

```bash
rtk git add src/customs_rag/api.py tests/test_api.py
rtk git commit -m "feat: expose persisted research web API"
```

### Task 9: CLI, MCP, doctor, evaluation, and project Codex config

**Files:**
- Create: `src/customs_rag/cli.py`
- Create: `src/customs_rag/mcp_server.py`
- Create: `tests/test_cli.py`
- Create: `tests/test_mcp_server.py`
- Create: `eval/smoke.jsonl`
- Create: `.codex/config.toml`
- Create: `AGENTS.md`

- [ ] **Step 1: Write adapter and command tests**

```python
def test_cli_search_json(cli_runner, configured_app):
    result = cli_runner.invoke(configured_app, ["search", "authority to deal", "--json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["hits"][0]["provision"] == "71AAAI"


def test_mcp_exposes_only_read_only_tools(mcp_server):
    assert set(tool_names(mcp_server)) == {
        "search_customs_law", "get_provision", "find_defined_term",
        "get_chunk", "list_legislation_versions",
    }
```

Test ingest/index/build ordering, live-index-owner error, doctor missing/stale/Codex
states, eval nonzero threshold, serve options, invalid dates/top_k, stdout/stderr
separation, MCP validation, and tariff warnings.

- [ ] **Step 2: Verify RED**

Run: `rtk uv run pytest tests/test_cli.py tests/test_mcp_server.py -q`
Expected: FAIL because adapters are missing.

- [ ] **Step 3: Implement thin adapters over settings and services**

Typer commands are exactly `ingest`, `index`, `build`, `search`, `get`,
`find-term`, `list-sources`, `eval`, `doctor`, and `serve`. `serve` constructs
settings, database, repository, retrieval service, runner, and
`create_app(settings, database, retrieval, runner)` before passing the app to
`uvicorn.run`; it warns on non-loopback hosts. FastMCP tools
return `model_dump(mode="json")` values and never construct their own retrieval
logic. `doctor` checks manifest inputs/checksums, normalized artifacts, PDF
alignment coverage, index metadata/checksum, SQLite migration, frontend files,
Codex executable/help flags, and Qdrant ownership.

Configure project MCP portably so a clone works from its repository root:

```toml
[mcp_servers.customs_law]
command = "uv"
args = ["run", "--project", ".", "customs-rag-mcp"]
required = true
```

`AGENTS.md` adds retrieval/citation/currency and no-legal-advice rules without
personal absolute-path imports. Seed `eval/smoke.jsonl` with exact expected
title/provision pairs for a Customs Act section, Regulation, tariff item, and
amendment item.

- [ ] **Step 4: Verify GREEN**

Run: `rtk uv run pytest tests/test_cli.py tests/test_mcp_server.py -q`
Expected: PASS.
Run: `rtk uv run customs-rag --help`
Expected: lists all ten commands.

- [ ] **Step 5: Commit Task 9**

```bash
rtk git add src/customs_rag/cli.py src/customs_rag/mcp_server.py tests/test_cli.py tests/test_mcp_server.py eval .codex/config.toml AGENTS.md
rtk git commit -m "feat: expose customs RAG through CLI and MCP"
```

### Task 10: React conversation workspace

**Files:**
- Create: `frontend/package.json`
- Create: `frontend/package-lock.json`
- Create: `frontend/tsconfig.json`
- Create: `frontend/vite.config.ts`
- Create: `frontend/index.html`
- Create: `frontend/src/main.tsx`
- Create: `frontend/src/App.tsx`
- Create: `frontend/src/api.ts`
- Create: `frontend/src/types.ts`
- Create: `frontend/src/components/ConversationPane.tsx`
- Create: `frontend/src/components/CitationChip.tsx`
- Create: `frontend/src/styles.css`
- Create: `frontend/src/test/setup.ts`
- Create: `frontend/src/App.test.tsx`

- [ ] **Step 1: Scaffold test configuration and write failing UI workflows**

Use Vitest, jsdom, Testing Library, user-event, React Router, React Markdown, and
a fake API/EventSource transport:

```tsx
it("creates a conversation, streams status, and selects a citation", async () => {
  const api = fakeApi().withCompletedAnswer({
    answer_markdown: "Customs may grant an **authority to deal**.",
    citations: [{ chunk_id: "C1901A00006:71aaai:v1:c1", label: "Customs Act 1901 s 71AAAI", source_id: "customs-act-v1", pdf_page_start: 212 }],
  });
  render(<App api={api} />);
  await userEvent.type(screen.getByLabelText("Ask about customs law"), "What is an authority to deal?");
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(await screen.findByText(/Searching legislation/)).toBeVisible();
  const citation = await screen.findByRole("button", { name: /Customs Act 1901 s 71AAAI/ });
  await userEvent.click(citation);
  expect(screen.getByTestId("reader-placeholder")).toHaveAttribute("data-page", "212");
});
```

Also test initial history loading, new/rename/delete, failed turns, warnings,
cancel, Markdown safety, disabled composer during active turn, SSE replay event
IDs, keyboard citation activation, tablet Chat/PDF tabs, and split persistence.

- [ ] **Step 2: Verify RED**

Run: `rtk npm --prefix frontend install`
Expected: creates a locked dependency tree.
Run: `rtk npm --prefix frontend test -- --run`
Expected: FAIL because application components are missing.

- [ ] **Step 3: Implement typed API transport and the balanced workspace**

Define exact transport types:

```ts
export interface DocumentState {
  source_id: string | null;
  page: number;
  zoom: number;
  split_ratio: number;
}

export interface TurnHandlers {
  onEvent(event: TurnEvent): void;
  onDisconnect(error: Error): void;
}

export interface ResearchApi {
  listConversations(): Promise<Conversation[]>;
  createConversation(title: string): Promise<Conversation>;
  listMessages(conversationId: string): Promise<Message[]>;
  createTurn(conversationId: string, question: string): Promise<Turn>;
  subscribe(turnId: string, handlers: TurnHandlers): () => void;
  cancelTurn(turnId: string): Promise<void>;
  saveDocumentState(conversationId: string, state: DocumentState): Promise<void>;
}
```

Implement a 43/57 CSS-grid layout with a keyboard-accessible draggable divider.
The left pane contains history, messages, safe Markdown, warnings, citation
buttons, status live region, and composer. The right pane receives the selected
citation through state but shows a reader placeholder until Task 11. Use native
EventSource and persist the last delivered event ID in turn state. Switch to
labelled Chat/PDF tabs below 900px.

- [ ] **Step 4: Verify GREEN and production compilation**

Run: `rtk npm --prefix frontend test -- --run`
Expected: PASS.
Run: `rtk npm --prefix frontend run build`
Expected: TypeScript and Vite build succeed.

- [ ] **Step 5: Commit Task 10**

```bash
rtk git add frontend
rtk git commit -m "feat: build persisted research conversation UI"
```

### Task 11: PDF.js complete-document reader and highlighting

**Files:**
- Create: `frontend/src/pdfText.ts`
- Create: `frontend/src/components/PdfReader.tsx`
- Create: `frontend/src/components/PdfReader.test.tsx`
- Modify: `frontend/src/App.tsx`
- Modify: `frontend/src/styles.css`
- Create: `frontend/e2e/research-workspace.spec.ts`
- Create: `frontend/playwright.config.ts`

- [ ] **Step 1: Write text matching, fallback, switching, and browser tests**

```ts
it("normalizes PDF text and returns highlight item ranges", () => {
  const items = ["The Collector may grant", " an authority\u00a0to deal", " with the goods."];
  expect(matchPdfQuote(items, "Collector may grant an authority to deal")).toEqual([
    { itemIndex: 0, start: 4, end: 23 },
    { itemIndex: 1, start: 0, end: 21 },
  ]);
});

it("opens the complete cited volume at the mapped page", async () => {
  render(<PdfReader citation={citation({ source_id: "customs-act-v1", pdf_page_start: 212 })} />);
  expect(await screen.findByLabelText("Customs Act 1901 authorised PDF")).toHaveAttribute(
    "data-source", "/api/pdfs/customs-act-v1",
  );
  expect(await screen.findByText("Page 212")).toBeVisible();
});
```

Test Unicode/soft-hyphen normalization, matches spanning text items, exact
rectangles, page-margin fallback, unmapped page-one warning, zoom/page controls,
same-volume scroll retention, cross-volume switching, source metadata, keyboard
focus, and reduced motion. Playwright uses a deterministic seeded backend to
ask, receive a citation, click it, and observe page/highlight state.

- [ ] **Step 2: Verify RED**

Run: `rtk npm --prefix frontend test -- --run`
Expected: FAIL because `PdfReader`/`matchPdfQuote` are missing.

- [ ] **Step 3: Implement PDF.js loading and overlay mapping**

Configure the bundled PDF.js worker. `PdfReader` keeps one loaded
`PDFDocumentProxy` per visited source, renders a virtualized continuous list,
and scrolls the cited page into view. For the selected page, concatenate
normalized text items while retaining normalized-index-to-item offsets; match
the normalized quote; convert matched item transforms to absolutely positioned
highlight rectangles over the text layer. When no match exists, render a
labelled amber page-edge marker. When no page exists, open page one and render
the mapping warning. Do not fetch or display extracted HTML instead of the PDF.

- [ ] **Step 4: Verify unit, build, and browser GREEN**

Run: `rtk npm --prefix frontend test -- --run`
Expected: PASS.
Run: `rtk npm --prefix frontend run build`
Expected: creates committed `frontend/dist/index.html` and hashed assets.
Run: `rtk npm --prefix frontend run test:e2e`
Expected: PASS for the seeded ask-to-highlight workflow.

- [ ] **Step 5: Commit Task 11**

```bash
rtk git add frontend
rtk git commit -m "feat: highlight citations in authorised PDFs"
```

### Task 12: Real corpus build, user workflows, documentation, and release readiness

**Files:**
- Create: `scripts/real_workflow.py`
- Create: `tests/test_real_corpus.py`
- Create: `README.md`
- Modify: `.gitignore`
- Modify: `corpus/README.md`
- Modify: `frontend/dist/**`

- [ ] **Step 1: Add real-corpus and authenticated workflow assertions**

Mark large tests `integration` and Codex tests `authenticated`:

```python
@pytest.mark.integration
def test_real_corpus_has_act_regulation_tariff_amendment_and_pdf_mappings(settings):
    repository = CorpusRepository.load(settings.normalized_path, settings.alignment_path)
    assert repository.get_provision("C1901A00006", "71AAAI", date(2026, 7, 16))
    assert repository.find_defined_term("airport", "C1901A00006", date(2026, 7, 16))
    assert any(source.instrument_kind == "regulation" for source in repository.list_sources())
    assert any(record.record_kind == "tariff_item" for record in repository.records)
    assert alignment_coverage(repository) >= 0.90
```

`scripts/real_workflow.py` creates a conversation through HTTP, asks one direct
Customs Act question with the installed authenticated Codex CLI, waits for
completion, validates every citation against the repository, downloads the
cited PDF range, and prints the conversation/citation/page summary. It exits
nonzero for `cannot_answer`, missing citations, invalid pages, or warnings omitted
from the stored answer.

- [ ] **Step 2: Establish acceptance RED, then build the actual corpus**

Run: `rtk uv run pytest tests/test_real_corpus.py -m integration -q`
Expected: FAIL because the normalized real-corpus artifacts have not been built
in the clean worktree.
Run: `rtk uv run customs-rag build`
Expected: builds every manifest volume or stops on a concrete parser,
alignment, or index invariant; no reported failure may be waived.

- [ ] **Step 3: Fix corpus-specific defects without weakening invariants**

For every failure, add the smallest focused regression fixture to the owning
unit test, reproduce RED there, fix parser/alignment/retrieval code, then rerun
the focused and real-corpus test. Do not lower the 90% operative-record alignment
threshold, remove expected provisions, or replace hybrid search with exact test
shortcuts. Add `README.md` commands for prerequisites, `uv sync --locked`, build,
serve, trusted remote binding, frontend development, source updates, doctor,
evaluation, troubleshooting, data leaving the machine through Codex, currency,
and legal-information limits.

- [ ] **Step 4: Run the complete verification matrix**

Run: `rtk uv sync --locked --all-groups`
Expected: succeeds from the lockfile.
Run: `rtk uv run pytest -q`
Expected: all routine Python tests PASS.
Run: `rtk uv run pytest tests/test_real_corpus.py -m integration -q`
Expected: PASS with at least 90% alignment.
Run: `rtk uv run ruff check src tests scripts`
Expected: PASS.
Run: `rtk uv run mypy src/customs_rag`
Expected: PASS.
Run: `rtk npm --prefix frontend ci`
Expected: locked install succeeds.
Run: `rtk npm --prefix frontend test -- --run`
Expected: PASS.
Run: `rtk npm --prefix frontend run build`
Expected: PASS and clean committed `frontend/dist`.
Run: `rtk npm --prefix frontend run test:e2e`
Expected: PASS.
Run: `rtk uv run customs-rag doctor`
Expected: all checks healthy.
Run: `rtk uv run customs-rag eval`
Expected: all checked-in retrieval cases meet their rank thresholds.

- [ ] **Step 5: Exercise real user workflows**

Start: `rtk uv run customs-rag serve --host 127.0.0.1 --port 8000`
Then run: `rtk uv run python scripts/real_workflow.py --base-url http://127.0.0.1:8000`
Expected: authenticated Codex answer with allow-listed citations and reachable PDF
page. Manually/browser-verify the direct provision, defined term, tariff warning,
cross-instrument switching, and restart/follow-up workflows from the design.

- [ ] **Step 6: Commit Task 12**

```bash
rtk git add README.md .gitignore corpus/README.md scripts tests/test_real_corpus.py frontend/dist src eval uv.lock
rtk git commit -m "docs: package and verify customs research application"
```

- [ ] **Step 7: Final review and requested GitHub delivery**

Run a final independent code review against the approved design, fix every
blocking/high-severity issue with a regression test, and rerun Step 4. Confirm
`rtk git status --short` is clean and the branch history contains all task
commits. Configure the requested SSH remote only after verification:

```bash
rtk git remote add origin git@github.com:johnsonjsyuen/australian-customs-rag.git
rtk git push -u origin feature/customs-rag
```

If `origin` already exists, verify it is exactly the requested URL before
changing or pushing it. Do not force-push.
