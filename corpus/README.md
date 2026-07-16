# Australian customs legislation corpus

This directory contains the official source snapshot used by Australian Customs
RAG. It was downloaded from the Australian Government's Federal Register of
Legislation on **16 July 2026** (Australia/Melbourne).

## Corpus contents

| Title | Register version | Compilation date / effect | Files |
| --- | --- | --- | --- |
| Customs Act 1901 | C2026C00161, compilation 191 | 2026-03-28 | 5 Word volumes and 5 authorised PDF volumes |
| Customs Tariff Act 1995 | C2026C00158, compilation 98, rectified version | 2026-04-01 to 2026-06-30 | 7 Word volumes and 7 authorised PDF volumes |
| Customs Regulation 2015 | F2026C00589, compilation 38 | 2026-07-01 | Word and authorised PDF |
| Treasury Laws Amendment (Fuel Excise Relief No. 2) Act 2026 | C2026A00059, as made | Schedule 1 commenced 2026-07-01 | Word and authorised PDF |

The official title corresponding to the requested “Customs Duty Act” is the
**Customs Tariff Act 1995**, which imposes customs duties and contains the tariff
schedules.

## Source-of-truth files

`manifest.json` is the authoritative machine-readable inventory. It records the
title and register IDs, compilation and inclusive effective dates, source URLs,
volume boundaries, local DOCX/PDF paths, and the relationship between tariff
compilation C98 and C2026A00059. `SHA256SUMS` records the downloaded-file hashes.

The files under `raw/` are intentionally checked in:

- DOCX volumes provide structured paragraphs, legislative headings, definitions,
  tables, and tariff rows for deterministic extraction.
- The matching authorised PDFs are the citation and display copies. The reader
  always loads the complete selected PDF and never modifies it.

Do not index DOCX and PDF as separate content; that duplicates legislation in
retrieval. Do not replace an authorised PDF with extracted HTML or a locally
modified document.

## Important currency note

At download time, the Register marked the Customs Tariff Act 1995 as having a
commenced unincorporated amendment. Its latest compilation (C98) ceased to be
current at the end of 2026-06-30. Schedule 1 items 1-4 of the Treasury Laws
Amendment (Fuel Excise Relief No. 2) Act 2026 commenced on 2026-07-01 and are
included in `raw/unincorporated-amendments/`.

For questions about the tariff on or after 2026-07-01, retrieve from both the
C98 compilation and that amending Act. Do not present C98 by itself as the fully
current tariff law. The Register reported no commenced unincorporated amendments
for the Customs Act 1901 or Customs Regulation 2015 at download time.

## Build outputs

From the repository root, build all checked-in volumes with:

```bash
uv sync --locked
uv run customs-rag build
uv run customs-rag doctor
```

The first index build downloads the local dense and BM25 embedding models. Stop
`uv run customs-rag serve` before rebuilding because embedded Qdrant has one live
owner.

Ingestion creates these ignored, reproducible artifacts:

- `normalized/provisions.jsonl` — canonical provision-aware chunks
- `normalized/pdf-alignment.jsonl` — authorised-PDF pages and highlight quotes
- `normalized/ingestion-report.json` — record counts, warnings, and input hashes

The disposable Qdrant index and index metadata are stored under the repository's
`.customs-rag/` directory. The official files, manifest, and `SHA256SUMS` remain
the durable inputs committed to Git.

## Extraction and retrieval rules

- Use the `.docx` files for text extraction and the corresponding authorised
  PDFs as the citation/source-of-truth copies. Do not index both formats as
  separate content, or retrieval results will be duplicated.
- Chunk on legislative structure: Part, Division, section/regulation, Schedule,
  tariff heading and item. Keep subsections with their parent provision where
  practical.
- Store at least: `title`, `title_id`, `register_id`, `compilation_number`,
  `compilation_date`, `effective_from`, `effective_to`, `volume`, `provision`,
  `source_url`, and `downloaded_at`.
- Preserve endnotes separately from operative provisions. They are useful for
  amendment history but can pollute answers if retrieved as substantive law.
- Date applicability is inclusive. Keep superseded and amending instruments
  explicitly versioned rather than silently combining them.

The application uses exact lookups for provisions and defined terms and a local
dense-plus-BM25 index for broader questions. PDF alignment is a sidecar: missing
alignment does not remove a record, but it degrades page navigation and must be
reported.

## Updating the snapshot

The project does not automatically crawl or consolidate new legislation:

1. Recheck each instrument's `/latest` page and any commenced, unincorporated
   amendments on the Federal Register.
2. Download every official DOCX volume and corresponding authorised PDF into
   `raw/`.
3. Update `manifest.json` with exact IDs, dates, URLs, volume boundaries, and
   amendment relationships.
4. Recalculate `SHA256SUMS` for every downloaded source.
5. Stop the service and run `uv run customs-rag build`.
6. Run `uv run customs-rag doctor` and `uv run customs-rag eval`; investigate
   checksum, parser, or PDF-alignment warnings rather than waiving them.

See the root [README](../README.md) for launch, remote access, MCP, development,
and troubleshooting instructions.

This dated corpus and the application provide legal information, **not legal advice**.
Check the Federal Register for the law applying at the relevant date and obtain
professional advice before acting on a legal conclusion.
