# Customs Legislation RAG Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a provision-aware, fully local hybrid-search corpus with CLI and read-only MCP interfaces that Codex can query with legal-version citations.

**Architecture:** Parse OPC-styled DOCX files into deterministic Pydantic records stored as JSONL, serve exact lookups from that durable representation, and build a disposable embedded Qdrant index with dense and BM25 named vectors fused by RRF. A service layer owns validation and currency warnings; Typer and FastMCP are thin adapters over that service.

**Tech Stack:** Python 3.11+, uv, Pydantic 2, python-docx/lxml, qdrant-client with FastEmbed, Typer, MCP FastMCP, pytest, Ruff, mypy

---

## File map

- `pyproject.toml`: package metadata, dependencies, scripts, and tool settings
- `src/customs_rag/models.py`: normalized records, source metadata, results, reports
- `src/customs_rag/settings.py`: repository-relative paths and embedding configuration
- `src/customs_rag/docx_parser.py`: body-order OPC-style and tariff-table parser
- `src/customs_rag/ingest.py`: manifest validation and atomic JSONL/report generation
- `src/customs_rag/repository.py`: exact JSONL lookup and date filtering
- `src/customs_rag/index.py`: FastEmbed/Qdrant build and hybrid query adapter
- `src/customs_rag/service.py`: public retrieval operations and legal-currency warnings
- `src/customs_rag/cli.py`: Typer command surface
- `src/customs_rag/mcp_server.py`: read-only FastMCP tools
- `tests/`: focused unit/adapter/CLI/MCP tests and synthetic DOCX fixtures
- `eval/smoke.jsonl`: provision-level retrieval acceptance cases
- `.codex/config.toml`: project-scoped MCP registration
- `AGENTS.md`: durable Codex retrieval/citation instructions plus imported RTK rule

### Task 1: Package foundation and normalized models

**Files:**
- Create: `pyproject.toml`
- Create: `src/customs_rag/__init__.py`
- Create: `src/customs_rag/models.py`
- Create: `src/customs_rag/settings.py`
- Create: `tests/test_models.py`

- [ ] **Step 1: Write failing model tests**

```python
from datetime import date

import pytest

from customs_rag.models import ProvisionRecord


def test_record_builds_deterministic_chunk_id() -> None:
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


def test_record_rejects_inverted_effective_dates() -> None:
    with pytest.raises(ValueError, match="effective_to"):
        ProvisionRecord.from_text(
            title="Customs Act 1901",
            title_id="C1901A00006",
            register_id="C2026C00161",
            volume=1,
            provision="1",
            heading="Short title",
            source_text="Text",
            effective_from=date(2026, 3, 28),
            effective_to=date(2026, 3, 27),
        )
```

- [ ] **Step 2: Run the tests and verify the import failure**

Run: `rtk uv run pytest tests/test_models.py -q`  
Expected: FAIL because `customs_rag.models` does not exist.

- [ ] **Step 3: Add package metadata and minimal models**

Define `ProvisionRecord` as a Pydantic model with every field in the design,
an ISO-date validator, `applies_on(date)`, and a `from_text` constructor. Generate IDs by
lowercasing a slug containing title ID, provision, volume, and one-based child
index. Define `SourceVersion`, `SearchHit`, `IngestionWarning`,
`IngestionReport`, and `IndexMetadata` in the same module. Define immutable
`Settings` defaults rooted from `Path.cwd()`:

```python
@dataclass(frozen=True)
class Settings:
    root: Path
    manifest_path: Path
    normalized_path: Path
    report_path: Path
    index_path: Path
    index_metadata_path: Path
    collection: str = "customs_legislation"
    dense_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    sparse_model: str = "Qdrant/bm25"

    @classmethod
    def from_root(cls, root: Path) -> "Settings":
        root = root.resolve()
        return cls(
            root=root,
            manifest_path=root / "corpus/manifest.json",
            normalized_path=root / "corpus/normalized/provisions.jsonl",
            report_path=root / "corpus/normalized/ingestion-report.json",
            index_path=root / ".customs-rag/qdrant",
            index_metadata_path=root / ".customs-rag/index-metadata.json",
        )
```

Configure console scripts `customs-rag = customs_rag.cli:app` and
`customs-rag-mcp = customs_rag.mcp_server:main`, plus pytest/Ruff/mypy settings.

- [ ] **Step 4: Run model tests and static checks**

Run: `rtk uv run pytest tests/test_models.py -q`  
Expected: PASS.  
Run: `rtk uv run ruff check src tests`  
Expected: PASS.

- [ ] **Step 5: Commit Task 1**

```bash
rtk git add pyproject.toml src/customs_rag tests/test_models.py
rtk git commit -m "feat: define customs RAG package and records"
```

### Task 2: Provision-aware DOCX parser

**Files:**
- Create: `src/customs_rag/docx_parser.py`
- Create: `tests/conftest.py`
- Create: `tests/test_docx_parser.py`

- [ ] **Step 1: Write failing body-order and hierarchy tests**

Create synthetic DOCX fixtures with `python-docx`: front-matter TOC paragraphs,
`LongT`, `ActHead 2`, `ActHead 3`, `ActHead 5`, `Definition`, subsection text,
and a three-column tariff table. Assert:

```python
records = DocxParser(max_chars=6_000).parse(path, source)
assert [r.provision for r in records[:2]] == ["1", "4"]
assert "Contents entry" not in " ".join(r.text for r in records)
assert records[1].part == "Part I—Introductory"
assert records[1].defined_terms == ["Airport"]

tariff = next(r for r in records if r.record_kind == "tariff_item")
assert tariff.provision == "0101.21.00"
assert "Pure-bred breeding animals" in tariff.text
assert "Free" in tariff.text
```

Also test `ItemHead` amendment records, merged-cell de-duplication, an endnote
source producing `operative=False`, and paragraph-boundary splitting with stable
child IDs.

- [ ] **Step 2: Run parser tests and verify failure**

Run: `rtk uv run pytest tests/test_docx_parser.py -q`  
Expected: FAIL because `DocxParser` does not exist.

- [ ] **Step 3: Implement document-order parsing**

Use `docx.document.Document.iter_inner_content()` when available, with an XML
body iterator fallback yielding `Paragraph` and `Table`. Maintain a hierarchy
state. Start after `LongT` or the first non-TOC `ActHead`/`ItemHead`. Parse
headings with:

```python
PROVISION_HEADING = re.compile(r"^(?P<id>[0-9]+[A-Z]*(?:\.[0-9A-Z]+)*)\s+(?P<title>.+)$")
TARIFF_CODE = re.compile(r"^[0-9]{4}(?:\.[0-9A-Z]{1,4}){0,3}$")
```

Flush the current record before a new provision/item. Convert tariff-code rows
to records; attach other table rows to the current record. Extract the first
term before ` means`, ` includes`, or ` has the same meaning` from `Definition`
paragraphs. Render the prefix through `ProvisionRecord.from_text()` and split
long bodies without splitting a paragraph or tariff row.

- [ ] **Step 4: Run parser tests and full local checks**

Run: `rtk uv run pytest tests/test_docx_parser.py -q`  
Expected: PASS.  
Run: `rtk uv run ruff check src tests`  
Expected: PASS.

- [ ] **Step 5: Commit Task 2**

```bash
rtk git add src/customs_rag/docx_parser.py tests/conftest.py tests/test_docx_parser.py
rtk git commit -m "feat: parse legislation by provision and tariff item"
```

### Task 3: Manifest ingestion and exact repository

**Files:**
- Create: `src/customs_rag/ingest.py`
- Create: `src/customs_rag/repository.py`
- Create: `tests/test_ingest.py`
- Create: `tests/test_repository.py`

- [ ] **Step 1: Write failing ingestion and repository tests**

Build a temporary manifest pointing at synthetic DOCX/PDF files. Assert that
`ingest_manifest()` writes sorted JSONL and a report only after all sources
succeed, records SHA-256 input checksums, rejects missing source files, and
fails if a non-endnote source returns no operative records.

For `CorpusRepository`, assert exact child reconstruction and inclusive dates:

```python
repo = CorpusRepository(jsonl_path)
result = repo.get_provision("C1901A00006", "71AAAI", as_of=date(2026, 7, 16))
assert result["provision"] == "71AAAI"
assert result["text"] == "first child\n\nsecond child"
assert repo.get_provision("C2004A04997", "9", as_of=date(2026, 7, 16)) is None
assert repo.find_defined_term("airport", title_id="C1901A00006")
```

- [ ] **Step 2: Run focused tests and verify failure**

Run: `rtk uv run pytest tests/test_ingest.py tests/test_repository.py -q`  
Expected: FAIL because ingestion/repository modules do not exist.

- [ ] **Step 3: Implement validated atomic ingestion and repository lookups**

Validate manifest shape with Pydantic. Resolve all manifest-relative paths from
the manifest directory. Map title metadata and per-volume DOCX/PDF URLs into a
`SourceVersion`, call `DocxParser`, sort records by title/volume/source order,
and write a same-directory temporary file followed by `Path.replace()`.

Implement `CorpusRepository` as an immutable in-memory tuple loaded from JSONL,
with `get_chunk`, `get_provision`, `find_defined_term`, `list_versions`, and
`iter_applicable(title_ids, as_of, operative_only)`. Exact provision matching is
case-insensitive but punctuation-preserving.

- [ ] **Step 4: Verify focused and cumulative tests**

Run: `rtk uv run pytest tests/test_ingest.py tests/test_repository.py -q`  
Expected: PASS.  
Run: `rtk uv run pytest -q`  
Expected: PASS.

- [ ] **Step 5: Commit Task 3**

```bash
rtk git add src/customs_rag/ingest.py src/customs_rag/repository.py tests/test_ingest.py tests/test_repository.py
rtk git commit -m "feat: ingest manifests and provide exact legal lookups"
```

### Task 4: Local hybrid Qdrant index

**Files:**
- Create: `src/customs_rag/index.py`
- Create: `tests/test_index.py`

- [ ] **Step 1: Write failing adapter tests with injected fakes**

Define fake dense/sparse embedders and a fake backend. Verify that index build
stores both named vectors, payloads preserve all legal metadata, query runs two
prefetch paths and RRF, title/date/operative filters are translated correctly,
`top_k` outside 1-25 is rejected, and stale corpus hashes are detected.

```python
hits = index.search(
    "authority to deal",
    title_ids=["C1901A00006"],
    as_of=date(2026, 7, 16),
    top_k=8,
    operative_only=True,
)
assert backend.last_query.fusion == "rrf"
assert {p.using for p in backend.last_query.prefetch} == {"dense", "bm25"}
assert hits[0].metadata["provision"] == "71AAAI"
```

- [ ] **Step 2: Run index tests and verify failure**

Run: `rtk uv run pytest tests/test_index.py -q`  
Expected: FAIL because the index adapter does not exist.

- [ ] **Step 3: Implement FastEmbed and Qdrant adapters**

Define small `DenseEmbedder`, `SparseEmbedder`, and `VectorBackend` protocols so
tests remain offline. Production adapters use FastEmbed and embedded
`QdrantClient(path=index_path)`. Create named dense and sparse vectors, upsert
stable UUID5 point IDs in batches, and query with dense/sparse `Prefetch` plus
`FusionQuery(Fusion.RRF)`. Build filters with `MatchAny`, boolean match, and ISO
date range conditions. Build into a uniquely named replacement collection,
verify its point count, then switch the stable alias and delete the previous
collection; if embedded local mode does not support aliases, close the client
and atomically replace a sibling temporary index directory instead. Persist
`IndexMetadata` atomically only after successful upserts. Translate Qdrant
local-lock errors into `IndexLockedError` instructing the operator to stop the
MCP server before rebuilding.

- [ ] **Step 4: Run adapter tests and static checks**

Run: `rtk uv run pytest tests/test_index.py -q`  
Expected: PASS.  
Run: `rtk uv run mypy src/customs_rag`  
Expected: PASS.

- [ ] **Step 5: Commit Task 4**

```bash
rtk git add src/customs_rag/index.py tests/test_index.py
rtk git commit -m "feat: add local dense and BM25 hybrid index"
```

### Task 5: Retrieval service and currency safeguards

**Files:**
- Create: `src/customs_rag/service.py`
- Create: `tests/test_service.py`

- [ ] **Step 1: Write failing service tests**

Inject a fake repository and search index. Test empty query rejection, bounded
results, exact lookups, absent provisions, and tariff currency warnings:

```python
response = service.search_customs_law(
    "fuel duty",
    title_ids=["C2004A04997"],
    as_of=date(2026, 7, 16),
)
assert response["warnings"] == [
    "Customs Tariff Act 1995 compilation C98 ended on 2026-06-30; "
    "read it with commenced amending Act C2026A00059 from 2026-07-01."
]
assert response["results"][0]["register_id"] == "C2026C00158"
```

- [ ] **Step 2: Run service tests and verify failure**

Run: `rtk uv run pytest tests/test_service.py -q`  
Expected: FAIL because `CustomsRagService` does not exist.

- [ ] **Step 3: Implement the public service contract**

Implement methods matching the design's MCP signatures. Normalize title ID and
date inputs, call exact repository methods for provisions/terms/chunks/sources,
call hybrid index only for search, serialize Pydantic objects using JSON mode,
and attach the tariff warning whenever the requested titles or returned results
contain `C2004A04997` for an `as_of` date on/after 2026-07-01.

- [ ] **Step 4: Run service and cumulative tests**

Run: `rtk uv run pytest tests/test_service.py -q`  
Expected: PASS.  
Run: `rtk uv run pytest -q`  
Expected: PASS.

- [ ] **Step 5: Commit Task 5**

```bash
rtk git add src/customs_rag/service.py tests/test_service.py
rtk git commit -m "feat: expose citation-safe customs retrieval service"
```

### Task 6: CLI, evaluation, MCP, and Codex configuration

**Files:**
- Create: `src/customs_rag/cli.py`
- Create: `src/customs_rag/mcp_server.py`
- Create: `tests/test_cli.py`
- Create: `tests/test_mcp_server.py`
- Create: `eval/smoke.jsonl`
- Create: `.codex/config.toml`
- Create: `AGENTS.md`
- Create: `.gitignore`

- [ ] **Step 1: Write failing CLI and MCP tests**

Use Typer's `CliRunner` with injected factories to test JSON stdout, diagnostics
on stderr, nonzero exit codes, `build` sequencing, `doctor` hash mismatch, and
`eval` missing-provision failure. Inspect FastMCP's registered tool manager (or
call undecorated tool functions) to assert the exact five read-only tool names,
argument validation, and structured responses.

```python
result = runner.invoke(app, ["search", "authority to deal", "--json"])
assert result.exit_code == 0
assert json.loads(result.stdout)["results"][0]["provision"] == "71AAAI"

assert set(tool_names) == {
    "search_customs_law", "get_provision", "find_defined_term",
    "get_chunk", "list_legislation_versions",
}
```

- [ ] **Step 2: Run adapter tests and verify failure**

Run: `rtk uv run pytest tests/test_cli.py tests/test_mcp_server.py -q`  
Expected: FAIL because CLI/MCP modules do not exist.

- [ ] **Step 3: Implement thin adapters and durable Codex guidance**

Create Typer commands for every design command. Centralize service construction
in `build_service(settings)` and keep imports of model-heavy adapters lazy so
`--help`, exact JSONL lookups, and tests do not initialize FastEmbed.

Create `FastMCP("Australian Customs Legislation")`, decorate exactly five
functions, and return service dictionaries without mutation tools. `main()` runs
STDIO transport. Register it project-locally:

```toml
[mcp_servers.customs_law]
command = "uv"
args = ["run", "--project", "/Users/johnsonyuen/CustomsAct", "customs-rag-mcp"]
cwd = "/Users/johnsonyuen/CustomsAct"
required = true
startup_timeout_sec = 30
tool_timeout_sec = 60
enabled_tools = ["search_customs_law", "get_provision", "find_defined_term", "get_chunk", "list_legislation_versions"]
```

Create `AGENTS.md` importing `/Users/johnsonyuen/.codex/RTK.md` and instructing
Codex to use `customs_law` tools before customs-law answers, cite provisions and
register IDs, reproduce currency warnings, and state that results are not legal
advice. Ignore `.venv/`, caches, `.customs-rag/`, and temporary normalized files.

- [ ] **Step 4: Verify CLI/MCP tests and help surfaces**

Run: `rtk uv run pytest tests/test_cli.py tests/test_mcp_server.py -q`  
Expected: PASS.  
Run: `rtk uv run customs-rag --help`  
Expected: lists all nine commands.  
Run: `rtk uv run python -c "from customs_rag.mcp_server import mcp; print(sorted(mcp._tool_manager._tools))"`  
Expected: the five specified tool names.

- [ ] **Step 5: Commit Task 6**

```bash
rtk git add src/customs_rag/cli.py src/customs_rag/mcp_server.py tests/test_cli.py tests/test_mcp_server.py eval .codex AGENTS.md .gitignore
rtk git commit -m "feat: connect customs retrieval to Codex via MCP"
```

### Task 7: Full-corpus build, retrieval acceptance, and documentation

**Files:**
- Modify: `corpus/README.md`
- Create: `README.md`
- Generate: `corpus/normalized/provisions.jsonl`
- Generate: `corpus/normalized/ingestion-report.json`
- Generate: `.customs-rag/qdrant/`
- Generate: `.customs-rag/index-metadata.json`
- Create: `tests/test_real_corpus.py`

- [ ] **Step 1: Write failing real-corpus structural tests**

Mark these tests `integration` and assert ingestion against the checked-in
manifest finds all titles, produces more than 1,000 operative records, preserves
section `71AAAI`, regulation `4`, tariff item `0101.21.00`, and at least one
unincorporated amendment item. Assert each record's source DOCX/PDF exists.

- [ ] **Step 2: Run ingestion integration test before generated artifacts**

Run: `rtk uv run pytest tests/test_real_corpus.py -q -m integration`  
Expected: FAIL because normalized artifacts/index are absent or full ingestion
has not yet been wired correctly.

- [ ] **Step 3: Fix corpus-specific parser issues through regression tests**

For every real source shape that fails, first add the smallest synthetic failing
case to `tests/test_docx_parser.py`, verify RED, then update the parser and verify
GREEN. Do not special-case filenames; express each fix as a style/table rule.

- [ ] **Step 4: Build and validate the complete local corpus**

Run: `rtk uv sync`  
Expected: dependencies installed.  
Run: `rtk uv run customs-rag build`  
Expected: normalized JSONL, report, Qdrant directory, and metadata created.  
Run: `rtk uv run customs-rag doctor`  
Expected: exit 0 with matching corpus/index hashes.  
Run: `rtk uv run customs-rag eval`  
Expected: all smoke cases pass.  
Run: `rtk uv run customs-rag get C1901A00006 71AAAI --json`  
Expected: section text and C2026C00161 metadata.  
Run: `rtk uv run customs-rag search "pure-bred breeding horses" --title-id C2004A04997 --json`  
Expected: tariff item `0101.21.00` appears in results.

- [ ] **Step 5: Document installation, rebuild, and Codex use**

Document `uv sync`, `customs-rag build`, `doctor`, CLI examples, the MCP restart
requirement, local model storage, the embedded-Qdrant rebuild lock, version
warnings, and how to update the corpus when new Register compilations arrive.

- [ ] **Step 6: Run final verification suite**

Run: `rtk uv run pytest -q`  
Expected: all tests pass.  
Run: `rtk uv run ruff check src tests`  
Expected: PASS.  
Run: `rtk uv run mypy src/customs_rag`  
Expected: PASS.  
Run: `rtk uv run customs-rag doctor`  
Expected: PASS.  
Run: `rtk uv run customs-rag eval`  
Expected: PASS.

- [ ] **Step 7: Commit Task 7**

```bash
rtk git add README.md corpus/README.md corpus/normalized tests/test_real_corpus.py
rtk git commit -m "feat: build and verify customs legislation corpus"
```
