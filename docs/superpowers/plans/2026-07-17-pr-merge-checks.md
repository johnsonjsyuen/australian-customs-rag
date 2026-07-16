# Pull Request Merge Checks Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Gate pull-request merges on the existing Python and frontend checks plus a deterministic real-Qdrant indexing integration test.

**Architecture:** A single GitHub Actions workflow exposes three stable job names for branch protection. A one-record JSONL fixture drives a focused integration test through the production embedded Qdrant backend while deterministic test embeddings keep CI offline and repeatable.

**Tech Stack:** GitHub Actions, Python 3.11, uv, pytest, Ruff, mypy, Node.js 22, npm, Vitest, ESLint, Vite, Playwright, embedded Qdrant.

---

### Task 1: Add the minimal indexing integration fixture

**Files:**
- Create: `tests/fixtures/index-record.jsonl`
- Create: `tests/test_build_integration.py`

- [ ] **Step 1: Add one normalized record fixture**

Create a single-line JSONL file containing one valid `ProvisionRecord` for Customs Act 1901 section 1 with an effective date of 2026-03-28, operative status, portable source paths, and searchable text containing `collector authority goods`.

- [ ] **Step 2: Write the fixture-driven integration test**

Create a test-local deterministic embedder returning a two-dimensional dense vector and one sparse term. The test must copy the fixture bytes to `Settings.normalized_path`, validate each JSONL line as a `ProvisionRecord`, build `QdrantHybridStore` without injecting a backend, search with the matching title and inclusive effective date filters, and assert that the fixture chunk ID is returned. Close the store in a `finally` block.

- [ ] **Step 3: Run the focused test**

Run: `uv run pytest tests/test_build_integration.py -q`

Expected: one passing test using a temporary embedded Qdrant directory and no model download.

- [ ] **Step 4: Commit the integration coverage**

Run:

```bash
git add tests/fixtures/index-record.jsonl tests/test_build_integration.py
git commit -m "test: cover fixture indexing with embedded qdrant"
```

### Task 2: Add the pull-request workflow

**Files:**
- Create: `.github/workflows/ci.yml`

- [ ] **Step 1: Add the workflow with stable check names**

Configure `pull_request` and default-branch `push` triggers, `contents: read`, and concurrency cancellation. Add these jobs:

- `Python`: locked uv sync, regenerate normalized artifacts with `uv run customs-rag ingest`, then run the complete pytest suite, Ruff, and strict mypy.
- `Frontend`: npm lockfile install, Vitest, ESLint, production build/typecheck, Chrome installation, and ordinary Playwright tests.
- `Index integration`: locked uv sync and only `tests/test_build_integration.py`.

Use Python 3.11 and Node.js 22. Cache uv and npm dependencies using the checked-in lockfiles. Keep the visible job names exactly `Python`, `Frontend`, and `Index integration` for branch-rule stability.

- [ ] **Step 2: Validate workflow syntax and schema**

Run: `uvx --from actionlint-py actionlint .github/workflows/ci.yml`

Expected: exit code 0 with no diagnostics.

- [ ] **Step 3: Commit the workflow**

Run:

```bash
git add .github/workflows/ci.yml
git commit -m "ci: require project checks on pull requests"
```

### Task 3: Verify every required check locally

**Files:**
- Verify only.

- [ ] **Step 1: Run complete Python verification**

Run:

```bash
uv sync --locked --all-groups
uv run pytest -q
uv run ruff check src tests scripts
uv run mypy src/customs_rag
```

Expected: every command exits 0.

- [ ] **Step 2: Run complete frontend verification**

Run:

```bash
npm --prefix frontend ci
npm --prefix frontend test -- --run
npm --prefix frontend run lint
npm --prefix frontend run build
npm --prefix frontend run test:e2e
```

Expected: every command exits 0; the authenticated live Playwright case is skipped.

- [ ] **Step 3: Re-run workflow validation and inspect the diff**

Run:

```bash
uvx --from actionlint-py actionlint .github/workflows/ci.yml
git diff --check HEAD~2..HEAD
git status --short
```

Expected: no workflow diagnostics, no whitespace errors, and a clean worktree.

### Task 4: Publish, require checks, and merge

**Files:**
- No repository file changes expected.

- [ ] **Step 1: Push the feature branch and open a pull request**

Push `codex/ci-merge-gates` and open a ready-for-review PR summarizing the three checks and fixture-driven Qdrant coverage.

- [ ] **Step 2: Preserve and update default-branch protection**

Inspect existing rulesets or branch protection first. Add `Python`, `Frontend`, and `Index integration` as required status checks without removing existing rules or adding unrelated approval requirements. If GitHub authentication is unavailable, report the exact three names and manual Settings path instead of mutating protection.

- [ ] **Step 3: Wait for authoritative PR checks**

Verify all three GitHub Actions jobs complete successfully. Investigate and fix any failure before proceeding.

- [ ] **Step 4: Merge the PR**

Merge only after GitHub reports all required checks green, then confirm the PR is merged and the default branch contains the workflow and integration test.
