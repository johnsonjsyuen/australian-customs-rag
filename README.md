# Australian Customs RAG

A local-first research application for the Australian **Customs Act 1901**,
**Customs Tariff Act 1995**, **Customs Regulation 2015**, and the commenced but
unincorporated 2026 tariff amendment. Ask questions in a persisted conversation,
open a cited authorised PDF beside the answer, and jump to the highlighted
legislation while keeping the complete PDF available.

The application runs locally with an embedded hybrid search index. Answer
generation uses your authenticated Codex CLI and can send the question,
conversation context, and retrieved legislative excerpts off the machine. See
[Data, deployment, and legal limits](#data-deployment-and-legal-limits) before
using it.

## Build and launch

Prerequisites:

- Git
- [`uv`](https://docs.astral.sh/uv/) (Python 3.11 or later is managed for you)
- an installed [Codex CLI](https://developers.openai.com/codex/cli/) on `PATH`
- an authenticated Codex session: run `codex login`, then `codex login status`

Clone, install from the lockfile, build the corpus, and start the service:

```bash
git clone https://github.com/johnsonjsyuen/australian-customs-rag.git
cd australian-customs-rag
uv sync --locked
uv run customs-rag build
uv run customs-rag serve
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000).

Web research always applies the law in force on the API server's current local
calendar date. The server stores that resolved date with each turn so retrieval,
saved answers, and citations use one authoritative date.

The first `build` downloads the local dense and BM25 embedding models and can
take longer than later rebuilds. It creates normalized records and an embedded
Qdrant index; it does not require a separate vector database. Model downloads
require network access and sufficient cache/disk space.

Node.js is **not required** for this normal workflow. The compiled React app in
`frontend/dist` is committed and served by Python. The application does not
manage a separate OpenAI API key; answer generation uses the existing Codex CLI
login of the user who runs the service.

## What is included

The checked-in corpus was downloaded from the Australian Government's Federal
Register of Legislation on 16 July 2026 (Australia/Melbourne):

| Instrument | Checked-in version |
| --- | --- |
| Customs Act 1901 | C2026C00161, compilation 191, effective 28 March 2026 |
| Customs Tariff Act 1995 | C2026C00158, rectified compilation 98, effective 1 April–30 June 2026 |
| Customs Regulation 2015 | F2026C00589, compilation 38, effective 1 July 2026 |
| Treasury Laws Amendment (Fuel Excise Relief No. 2) Act 2026 | C2026A00059, as made; relevant Schedule 1 items commenced 1 July 2026 |

The legislation sometimes informally requested as the “Customs Duty Act” is the
**Customs Tariff Act 1995**, which imposes customs duties and contains the tariff
schedules. See [corpus/README.md](corpus/README.md) and
`corpus/manifest.json` for exact sources, volumes, URLs, and checksums.

DOCX volumes supply structured extraction text. The corresponding official,
authorised PDFs are the displayed and cited source copies. Generated data lives
in:

- `corpus/normalized/` — parsed records, alignment sidecar, and ingestion report
- `.customs-rag/qdrant/` — disposable local hybrid index
- `.customs-rag/index-metadata.json` — index models and corpus checksum
- `.customs-rag/app.db` — conversations, messages, citations, and reader state

These generated paths are ignored by Git and can be rebuilt from the manifest
and checked-in sources.

## Command-line research and maintenance

`build` runs `ingest` and then `index`. The stages can also be run separately:

```bash
uv run customs-rag ingest
uv run customs-rag index
```

Stop the web service before `index` or `build`; embedded Qdrant permits one live
owner. A replacement index is activated only after every point is inserted and
verified, so a model or build failure preserves the prior working index.

Examples of direct research commands:

```bash
uv run customs-rag search "When may an authority to deal be granted?"
uv run customs-rag search "duty for breeding horses" --as-of 2026-07-01 --top-k 8
uv run customs-rag get C1901A00006 71AAAI --as-of 2026-07-01
uv run customs-rag find-term airport --title-id C1901A00006
uv run customs-rag list-sources
```

Add `--json` to research/build commands for machine-readable output. Use the
readiness and checked-in retrieval evaluations after building:

```bash
uv run customs-rag doctor
uv run customs-rag eval
```

`doctor` checks source checksums, normalized records, PDF alignment coverage,
index currency, SQLite migrations, frontend assets, Codex CLI capabilities, and
embedded-Qdrant ownership.

## Use from Codex through MCP

The repository-local `.codex/config.toml` preserves the read-only
`customs_law` MCP registration but disables it by default, so routine Codex
development sessions do not start it. Enable it explicitly for a legislation
research session from the repository root:

```bash
codex -c mcp_servers.customs_law.enabled=true
```

For example, ask:

> Using the customs_law tools, what does section 71AAAI of the Customs Act 1901
> provide as at 1 July 2026? Cite the authorised PDF page.

`AGENTS.md` directs Codex to retrieve before answering, cite the applicable
version, retain the tariff currency warning, and present legal information rather
than legal advice. The MCP server exposes only these read operations:

- `search_customs_law`
- `get_provision`
- `find_defined_term`
- `get_chunk`
- `list_legislation_versions`

It can also be started directly as a stdio MCP process with
`uv run customs-rag-mcp`. Codex starts the registered server only when the
configuration override above enables it.

## Trusted remote use

The default bind is loopback-only. To listen on a private, trusted network:

```bash
uv run customs-rag serve --host 0.0.0.0 --port 8000
```

Version 1 has **no authentication or multi-user isolation**. Do not expose that
bind directly to the public internet. Use a firewall and an authenticated reverse
proxy, or keep the service bound to loopback on the remote host and tunnel it:

```bash
ssh -L 8000:127.0.0.1:8000 user@remote-host
```

Then open `http://127.0.0.1:8000` locally. If the browser cannot connect, check
the bind address, port, SSH tunnel, firewall/security group, and reverse-proxy
support for server-sent events and HTTP byte ranges.

## Updating legislation and rebuilding

The application does not crawl or consolidate new law automatically. To update
the corpus:

1. Check each instrument on the Federal Register for a later compilation and
   for commenced, unincorporated amendments.
2. Download every official DOCX volume and matching authorised PDF into
   `corpus/raw/`.
3. Update `corpus/manifest.json` with exact title/register IDs, compilation and
   inclusive effective dates, volume boundaries, URLs, and amendment relations.
4. Update `corpus/SHA256SUMS` for the downloaded files.
5. Stop `customs-rag serve`, then run `uv run customs-rag build`.
6. Run `uv run customs-rag doctor` and `uv run customs-rag eval`, and inspect any
   ingestion or PDF-alignment warnings before relying on the result.

Never replace an authorised PDF with extracted HTML or a locally modified copy.
Parser or aligner changes should be tested before rebuilding the real corpus.

## Frontend development

Normal users do not need this section. Frontend development requires Node.js 22
or later; the Vite development server proxies `/api` to the Python service on
port 8000.

```bash
npm --prefix frontend ci
uv run customs-rag serve
# In another terminal:
npm --prefix frontend run dev
```

Open `http://127.0.0.1:5173`. Run the frontend checks and rebuild committed
assets with:

```bash
npm --prefix frontend test -- --run
npm --prefix frontend run typecheck
npm --prefix frontend run lint
npm --prefix frontend run build
npm --prefix frontend run test:e2e
```

`npm --prefix frontend run build` replaces `frontend/dist`; include that output
when frontend behavior changes.

Python development checks are managed by `uv`:

```bash
uv sync --locked --all-groups
uv run pytest -q
uv run ruff check src tests scripts
uv run mypy src/customs_rag
```

The large official-corpus check is:

```bash
uv run pytest tests/test_real_corpus.py -m integration -q
```

With a running service and authenticated Codex CLI, the end-to-end workflow is:

```bash
uv run python scripts/real_workflow.py --base-url http://127.0.0.1:8000
```

To exercise the same real service through the browser UI, including a current-law
follow-up turn and citation navigation into the full authorised PDF, run:

```bash
CUSTOMS_RAG_LIVE_URL=http://127.0.0.1:8000 \
  npm --prefix frontend run test:e2e -- --grep "real current-law turn"
```

The live browser test is opt-in because it uses the authenticated Codex CLI and
the real corpus. The ordinary `test:e2e` command keeps it skipped.

## Troubleshooting

### Codex is missing or not authenticated

Run `codex --version`, `codex login`, and `codex login status`. Ensure the same
user running the web service has access to the stored Codex credentials. Then run
`uv run customs-rag doctor`. A Codex login problem is separate from a corpus or
retrieval failure.

### The first index build cannot download a model

Confirm outbound network access, proxy configuration, free disk space, and write
access to the model cache. Rerun `uv run customs-rag index`; a failed replacement
does not remove an already-active index.

### Doctor reports a stale or missing index

Stop the server. If legislation inputs changed, run `uv run customs-rag build`;
if normalized JSONL is already correct, run `uv run customs-rag index`. Do not
copy index metadata between different normalized corpora.

### Qdrant reports a live owner

Stop `uv run customs-rag serve`, then retry the index/build/doctor command. The
owner marker records the PID and start time. Do not delete a marker belonging to
a live process; a marker whose PID is no longer alive can be replaced safely by
the next build.

### A citation opens the wrong page or has no highlight

Run `uv run customs-rag doctor` and inspect
`corpus/normalized/ingestion-report.json` and
`corpus/normalized/pdf-alignment.jsonl`. The reader falls back to a labelled page
marker when exact browser text matching fails, or page one when no mapping exists.
Verify the DOCX/PDF pair and rebuild rather than editing the authorised PDF.

### The web UI or remote browser does not load

For a local run, confirm `frontend/dist/index.html` exists and port 8000 is free.
For a remote run, use the trusted-remote guidance above. Reverse proxies must
forward `/api`, preserve server-sent event streams, and support PDF `Range`
requests. Node/Vite is not needed to repair a normal clone whose committed
`frontend/dist` is intact.

## Data, deployment, and legal limits

- Legislative source files, normalized records, embeddings, Qdrant data, and
  SQLite conversation history are stored locally by this application.
- Questions asked through the web app are answered by the authenticated Codex
  CLI. The question, conversation context, warnings, and selected legislative
  excerpts can leave the machine and be processed by the configured Codex/OpenAI
  service. Do not enter confidential information unless that use is acceptable
  under your policies.
- Read-only Codex sandboxing constrains local tool access; it does not make answer
  generation offline.
- The service is designed for one user on a local machine or trusted server. It
  has no authentication, authorization, or tenant isolation.
- The corpus is a dated snapshot, not an automatically current consolidation.
  Always confirm the legislation and relevant date on the Federal Register.

### Tariff currency warning

For research on or after **1 July 2026**, Customs Tariff Act compilation C98 must
be read with the commenced but unincorporated amending Act **C2026A00059**. The
application warns and retrieves across that transition; it does not create its
own consolidated Act. Do not present C98 alone as the fully current tariff law
after 30 June 2026.

This project provides legal information and research assistance, **not legal advice**.
Citations, extracted text, effective dates, and PDF mappings can be
incomplete or wrong. Check the current Federal Register of Legislation and seek
qualified professional advice before acting on a legal conclusion.
