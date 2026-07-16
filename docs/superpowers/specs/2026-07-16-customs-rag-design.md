# Local Australian Customs Legislation RAG Design

**Date:** 2026-07-16  
**Status:** Approved for implementation by the user's “implement it” instruction

## Objective

Build a local, reproducible retrieval system over the downloaded Customs Act
1901, Customs Tariff Act 1995, Customs Regulation 2015, and the commenced but
unincorporated 2026 tariff amendment. Codex must be able to search the corpus
through read-only MCP tools and receive provision-level text with legal-version
metadata and source paths.

The implementation must not generate legal answers itself. It retrieves
grounded source passages; Codex remains responsible for synthesis and must cite
the returned title, provision, register ID, effective dates, and source.

## Selected approach

Use a Python package with four explicit boundaries:

1. A deterministic DOCX parser converts source documents into normalized JSONL.
2. A repository provides exact lookups over normalized records.
3. A local Qdrant index provides hybrid dense-and-BM25 retrieval.
4. A service exposes the same operations through a CLI and an MCP server.

Qdrant runs in embedded local-path mode and persists under `.customs-rag/qdrant`.
FastEmbed computes both dense and sparse representations locally. Indexing is an
offline operation; the MCP server and an indexing command must not open the same
embedded Qdrant path concurrently. The CLI reports this constraint with a
specific remediation message.

## Inputs and generated artifacts

Authoritative input metadata comes from `corpus/manifest.json`. DOCX files are
the extraction inputs and corresponding PDFs remain the authoritative citation
copies.

Generated files are:

- `corpus/normalized/provisions.jsonl`: canonical parsed records
- `corpus/normalized/ingestion-report.json`: source counts, record counts,
  warnings, and input checksums
- `.customs-rag/qdrant/`: disposable local search index
- `.customs-rag/index-metadata.json`: embedding models, corpus checksum, record
  count, and indexing timestamp

Normalized JSONL is the durable intermediate representation. The Qdrant index
can always be rebuilt from it.

## Normalized record model

Every record contains:

- `chunk_id`: deterministic identifier derived from title ID, provision or
  tariff code, volume, and child index
- `title`, `title_id`, `register_id`, `compilation_number`
- `compilation_date`, `effective_from`, `effective_to`
- `volume`, `contents`, `source_docx`, `source_pdf`, `source_url`
- `instrument_kind`: `act`, `regulation`, or `amending_act`
- `part`, `division`, `subdivision`, `schedule`, and `chapter` when present
- `provision`, `heading`, and `parent_provision`
- `record_kind`: `provision`, `tariff_item`, `definition`, or `endnote`
- `defined_terms`: terms introduced by definition paragraphs within the record
- `operative`: false for endnotes, true otherwise
- `amendment_status`: `incorporated`, `unincorporated`, or `not_applicable`
- `text`: complete retrieval text, including a compact title and hierarchy
  prefix followed by the source wording
- `chunk_index` and `chunk_count`

Dates use ISO `YYYY-MM-DD` strings. Missing end dates are null. A record is
applicable to an `as_of` date when `effective_from <= as_of` and either
`effective_to` is null or `as_of <= effective_to`.

## DOCX parsing rules

The parser iterates paragraphs and tables in document-body order. It skips
cover pages and tables of contents, beginning operative parsing after the long
title or first non-TOC legislative heading.

Office of Parliamentary Counsel paragraph styles drive structure:

- `ActHead 2` through `ActHead 4` update Part, Division, Subdivision, Schedule,
  or Chapter hierarchy.
- `ActHead 5` starts a section or regulation record. Its leading identifier is
  the provision and the remainder is the heading.
- `ItemHead` starts an amending item record.
- `Definition` paragraphs contribute defined-term metadata while remaining in
  their parent provision text.
- `subsection`, `subsection2`, `paragraph`, nested paragraph styles,
  `SubsectionHead`, `Penalty`, and notes remain in source order.

Tariff tables are handled specially. A row whose first cell resembles a tariff
heading or code becomes an individual `tariff_item` record containing the code,
description, duty rate, current Chapter hierarchy, and inherited table heading.
Non-tariff tables are rendered as pipe-separated rows and attached to the
current provision. Repeated merged-cell text is de-duplicated within a row.

Endnote-only volumes are ingested as `endnote` records with `operative=false`.
The amending Act is marked `unincorporated`; its Schedule 1 items retain the
relationship to the Customs Tariff Act stated in the manifest.

Records longer than 6,000 characters are split at paragraph or table-row
boundaries. Every child repeats the title, hierarchy, provision, heading, and
version prefix. Exact provision lookup rejoins children in `chunk_index` order.

## Hybrid index and retrieval

Each record is stored as one Qdrant point with named vectors:

- `dense`: a local FastEmbed sentence-transformer vector
- `bm25`: a local sparse BM25 vector with IDF weighting

Search runs both paths, over-fetches candidates, and fuses rankings with
reciprocal-rank fusion. Payload filters support title IDs, operative status, and
effective dates. Search results include the fused score and complete normalized
metadata.

Default search retrieves eight results. `top_k` is constrained to 1-25. Empty
queries are rejected. Exact provision and defined-term requests use the JSONL
repository instead of approximate vector search.

The initial dense model is `sentence-transformers/all-MiniLM-L6-v2`; the sparse
model is `Qdrant/bm25`. Both model names are configuration values recorded in
index metadata so a later quality evaluation can replace them without changing
the public interfaces.

## CLI

The `customs-rag` executable provides:

- `ingest`: parse all manifest DOCX inputs and atomically replace normalized
  artifacts
- `index`: rebuild Qdrant from normalized JSONL
- `build`: run ingestion and indexing sequentially
- `search QUERY`: hybrid retrieval with JSON or readable output
- `get TITLE_ID PROVISION`: exact provision lookup
- `find-term TERM`: exact defined-term lookup, optionally filtered by title
- `list-sources`: display indexed legislation versions and currency warnings
- `eval`: run the checked-in smoke retrieval cases and return a nonzero status
  when expected provisions are absent from the top results
- `doctor`: verify inputs, generated artifacts, models, index metadata, and
  corpus/index checksum agreement

Commands use repository-relative defaults but accept explicit manifest,
normalized-file, and index-path options for tests and alternate installations.
Machine-readable output goes to stdout; diagnostics and progress go to stderr.

## MCP server

The `customs-rag-mcp` executable uses FastMCP over STDIO and exposes only
read-only tools:

- `search_customs_law(query, title_ids=None, as_of=None, top_k=8,
  operative_only=True)`
- `get_provision(title_id, provision, as_of=None)`
- `find_defined_term(term, title_id=None, as_of=None)`
- `get_chunk(chunk_id)`
- `list_legislation_versions()`

Tool responses are structured JSON-compatible objects and never hide currency
warnings. Searches concerning the Customs Tariff Act on or after 2026-07-01
include a warning that compilation C98 must be read with amending Act
C2026A00059.

Project `.codex/config.toml` registers the STDIO server. `AGENTS.md` tells Codex
to use the MCP tools before answering customs-law questions, cite returned
provisions and versions, disclose currency warnings, and avoid treating the
output as legal advice.

## Errors and operational safety

- Missing or malformed manifest entries fail ingestion before outputs change.
- Missing DOCX files identify the exact manifest path and source entry.
- Parser warnings are recorded with source file and element position; a source
  producing zero operative records is a hard failure.
- Normalized output and metadata use temporary files followed by atomic rename.
- Indexing builds a replacement collection and switches only after all records
  are inserted successfully.
- Model-download or embedding failures leave the previous index intact.
- MCP startup fails clearly when normalized artifacts or the index are absent,
  instructing the user to run `customs-rag build`.
- All MCP tools are read-only and use bounded result sizes.

## Testing and acceptance

Development follows test-driven development. Unit tests use small synthetic
DOCX fixtures and injected fake embedders/indexes; routine tests do not download
models or require network access.

Coverage includes:

- body-order parsing and TOC exclusion
- hierarchy and provision detection
- definition extraction
- tariff-table row preservation
- endnote and unincorporated-amendment metadata
- deterministic IDs and long-record splitting
- date and title filters
- dense/sparse fusion through an index test double
- exact provision reconstruction
- CLI JSON/error behavior
- MCP tool validation and currency warnings
- stale-index detection

An opt-in integration test builds a temporary real local Qdrant collection with
FastEmbed. Final acceptance additionally runs the complete corpus build,
`doctor`, smoke retrieval evaluation, and representative exact lookups for a
Customs Act section, a regulation, a tariff code, and the 2026 amendment.

## Non-goals

- Generating legal advice or autonomous legal conclusions
- Automatically consolidating the unincorporated tariff amendment into C98
- OCR, because the supplied DOCX files contain structured text
- A web user interface
- Remote hosting, authentication, or multi-user concurrency
- Historical-version crawling beyond the downloaded corpus
