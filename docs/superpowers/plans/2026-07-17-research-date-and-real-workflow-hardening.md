# Research-Date and Real-Workflow Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make every web research turn use a persisted, user-visible legal snapshot date, eliminate false defined-term matches, and prove representative questions open the exact supporting page in the complete authorised PDF.

**Architecture:** The browser supplies an explicit local-calendar date with each question. SQLite stores that date on the turn; the supervisor reloads the stored value and passes it through retrieval and prompt construction, making persistence rather than question wording authoritative. Exact definition lookup verifies that the requested term occurs in each returned chunk, while answer-specific PDF quote location remains the final page/highlight authority.

**Tech Stack:** Python 3.11+, SQLite, FastAPI/Pydantic, Qdrant, Codex CLI, React 19/TypeScript, Vitest, pytest, uv

---

## File map

- `src/customs_rag/database.py`: ordered schema migrations and persisted turn date
- `src/customs_rag/api.py`: required request date, supervisor propagation, API/SSE payloads
- `src/customs_rag/models.py`: authoritative research date in prompt context
- `src/customs_rag/codex_runner.py`: explicit prompt field for the persisted date
- `src/customs_rag/index.py`: defensive filter invariants
- `src/customs_rag/repository.py`: precise per-chunk defined-term results
- `frontend/src/{types,api,App}.tsx`: typed date flow and per-conversation state
- `frontend/src/components/ConversationPane.tsx`: accessible date control and visible snapshot badge
- `scripts/real_workflow.py`: explicit snapshot-date argument for authenticated acceptance
- matching backend/frontend tests: regression coverage and red/green evidence

### Task 1: Persist a research date on every new web turn

**Files:**
- Modify: `src/customs_rag/database.py`
- Modify: `tests/test_database.py`

- [ ] **Step 1: Write migration and persistence tests**

Add tests that create a v1 database, migrate it to v2, and assert legacy turns have `as_of is None`; then create a new turn using `date(2026, 7, 1)`, reopen the database, and assert the exact date survives. Assert the parent conversation exposes that latest value as `last_as_of`. New-turn calls without a date must be rejected by the Python signature.

```python
turn = database.start_turn(conversation.id, "What rate applies?", date(2026, 7, 1))
assert turn.as_of == date(2026, 7, 1)
assert database.schema_version == LATEST_DATABASE_SCHEMA_VERSION == 2
```

- [ ] **Step 2: Verify RED**

Run: `rtk uv run pytest tests/test_database.py -q`
Expected: FAIL because schema v2, `TurnRow.as_of`, and the third `start_turn` argument do not exist.

- [ ] **Step 3: Implement ordered v1/v2 migrations**

Keep the original v1 statements unchanged. Add `LATEST_DATABASE_SCHEMA_VERSION = 2`, apply `ALTER TABLE turns ADD COLUMN as_of_date TEXT` only when upgrading from v1, store ISO dates on all newly created turns, and decode nullable legacy values in `_turn_from_row`. Extend `ConversationRow` and `_CONVERSATION_SELECT` so `last_as_of` is the nullable date from the same latest turn selected for `last_turn_id`.

- [ ] **Step 4: Verify GREEN**

Run: `rtk uv run pytest tests/test_database.py -q`
Expected: all database tests PASS.

### Task 2: Make the persisted date authoritative through API, retrieval, SSE, and Codex

**Files:**
- Modify: `src/customs_rag/api.py`
- Modify: `src/customs_rag/models.py`
- Modify: `src/customs_rag/codex_runner.py`
- Modify: `tests/test_api.py`
- Modify: `tests/test_models.py`
- Modify: `tests/test_codex_runner.py`

- [ ] **Step 1: Write failing contract tests**

Require `{ "question": "...", "as_of": "2026-07-01" }`. Assert the returned turn and retrieval SSE event expose `as_of`, the database contains the same date, and a different date embedded in the question does not override it. Add a prompt test for a dedicated `<research_date>2026-07-01</research_date>` field.

```python
response = client.post(path, json={"question": "What applied in 2024?", "as_of": "2026-07-01"})
assert response.json()["as_of"] == "2026-07-01"
assert retrieval.calls == [("What applied in 2024?", date(2026, 7, 1))]
```

- [ ] **Step 2: Verify RED**

Run: `rtk uv run pytest tests/test_api.py tests/test_models.py tests/test_codex_runner.py -q`
Expected: focused assertions FAIL because the date is neither accepted nor propagated.

- [ ] **Step 3: Implement the smallest complete flow**

Add `research_date: date` to `PromptContext`. `_TurnBody` requires `as_of: date`; `POST /turns` persists it. `TurnSupervisor` reloads `TurnRow.as_of`, refuses legacy-null running turns, calls `retrieval.search(question, as_of=turn.as_of)`, includes the date in retrieval events, and passes it explicitly to `build_context(response, research_date=turn.as_of)`. Health compares SQLite against `LATEST_DATABASE_SCHEMA_VERSION` rather than a literal. API conversation and turn payloads serialize `last_as_of`/`as_of` as ISO dates. The prompt emits the dedicated date field outside user text.

- [ ] **Step 4: Verify GREEN**

Run: `rtk uv run pytest tests/test_api.py tests/test_models.py tests/test_codex_runner.py -q`
Expected: all focused tests PASS.

### Task 3: Harden retrieval date-filter invariants

**Files:**
- Modify: `src/customs_rag/index.py`
- Modify: `src/customs_rag/service.py`
- Modify: `tests/test_index.py`
- Modify: `tests/test_service.py`

- [ ] **Step 1: Write failing invariant tests**

Add an embedded-Qdrant test containing one current non-tariff record, one expired non-tariff record, the C98 cutoff record, and a current amendment record. An omitted service date resolved by an injected `today=lambda: date(2026, 7, 17)` must exclude the unrelated expired record while preserving only legally allowed overlay versions. Add a unit test that `effective_date_scopes` without a primary `as_of` raises `ValueError` and that every scope requires at least one title ID.

- [ ] **Step 2: Verify RED**

Run: `rtk uv run pytest tests/test_index.py tests/test_service.py -q`
Expected: invariant tests FAIL against the permissive filter builder and hard-coded clock.

- [ ] **Step 3: Implement deterministic date resolution and guardrails**

Inject a callable clock into `RetrievalService`, resolve exactly once per public method, and reject logically broadening filter combinations before producing Qdrant conditions. Keep the post-commencement tariff overlay available to retrieval, but emit its warning and mandatory amendment context only when returned/exact hits make the Customs Tariff Act relevant.

- [ ] **Step 4: Verify GREEN**

Run: `rtk uv run pytest tests/test_index.py tests/test_service.py -q`
Expected: all retrieval tests PASS.

### Task 4: Eliminate false per-chunk defined-term matches

**Files:**
- Modify: `src/customs_rag/repository.py`
- Modify: `tests/test_repository.py`
- Modify: `tests/test_real_corpus.py`

- [ ] **Step 1: Write the failing regression**

Construct two children from one provision that both inherit `defined_terms=["petrol"]`, but only child 1 contains `petrol`. Assert `find_defined_term("petrol", ...)` returns child 1 only. On the real corpus, assert the Customs Regulation result text itself contains the requested normalized term.

- [ ] **Step 2: Verify RED**

Run: `rtk uv run pytest tests/test_repository.py::test_defined_term_results_contain_the_term_in_that_chunk -q`
Expected: FAIL with both children returned.

- [ ] **Step 3: Filter the indexed candidates by chunk text**

After metadata lookup and date/title checks, retain only records whose normalized text contains the normalized term. Do not rebuild the corpus or alter provision-level metadata in this hardening pass.

- [ ] **Step 4: Verify GREEN**

Run: `rtk uv run pytest tests/test_repository.py tests/test_real_corpus.py -q`
Expected: all repository and real-corpus tests PASS.

### Task 5: Add a visible, accessible snapshot-date control

**Files:**
- Modify: `frontend/src/types.ts`
- Modify: `frontend/src/api.ts`
- Modify: `frontend/src/App.tsx`
- Modify: `frontend/src/components/ConversationPane.tsx`
- Modify: `frontend/src/styles.css`
- Modify: `frontend/src/App.test.tsx`
- Modify: `frontend/e2e/research-workspace.spec.ts`

- [ ] **Step 1: Write failing React and transport tests**

Change the fake API to record `(conversationId, question, asOf)`. Assert the date input defaults using local calendar fields, changing it sends the selected date, and switching conversations restores each conversation's `last_as_of` when available. Assert the selected date is shown beside persisted answers/active research.

- [ ] **Step 2: Verify RED**

Run: `rtk npm --prefix frontend test -- --run`
Expected: tests FAIL because no date control or typed date argument exists.

- [ ] **Step 3: Implement the typed UI flow**

Add `as_of` to `Turn` and `last_as_of` to `Conversation`. Change `createTurn(id, question, asOf)`. Compute today with `getFullYear()`, `getMonth() + 1`, and `getDate()` rather than UTC conversion. Render an accessible `type="date"` input labelled `Research date`, pass it with `onSend`, and keep the backend-returned value visible in turn status/history.

- [ ] **Step 4: Verify GREEN and rebuild committed assets**

Run: `rtk npm --prefix frontend test -- --run`
Expected: all frontend tests PASS.
Run: `rtk npm --prefix frontend run lint`
Expected: PASS.
Run: `rtk npm --prefix frontend run typecheck`
Expected: PASS.
Run: `rtk npm --prefix frontend run build`
Expected: PASS and update `frontend/dist`.

### Task 6: Prove real workflows and release state

**Files:**
- Modify: `scripts/real_workflow.py`
- Modify: `tests/test_real_workflow.py`
- Modify if failures require a regression: owning source/test files only
- Modify: `README.md` if launch or snapshot-date behavior is undocumented

- [ ] **Step 1: Update the authenticated workflow date contract test-first**

Add `--as-of YYYY-MM-DD`, default it from the local calendar date, submit it as the structured API field, and assert in `tests/test_real_workflow.py` that the request contains the exact selected date and the returned turn echoes it.

- [ ] **Step 2: Run focused backend and frontend suites**

Run the commands from Tasks 1–5 and repair only evidence-backed failures through new red/green cycles.

- [ ] **Step 3: Run representative authenticated workflows**

Against the compiled FastAPI app, ask: section 71AAAI subsection 2; the definition of `petrol`; tariff classification of pure-bred breeding horses on 2026-07-01; fuel rate amendment item 1; and the passenger interaction between section 71AAAB and regulation 28. Verify non-refusal where the supplied law supports an answer, allow-listed verbatim citations, exact authorised-PDF pages, and visible highlights.

- [ ] **Step 4: Exercise the browser workspace**

Create a fresh conversation in the compiled React UI, select the snapshot date, submit a question, wait for the real SSE completion, click a citation, and verify the complete authorised PDF remains loaded at the answer-specific page with a visible quote highlight. Delete the temporary conversation afterward.

- [ ] **Step 5: Run the complete release matrix**

```bash
rtk uv sync --locked --all-groups
rtk uv run pytest -q
rtk uv run ruff check src tests scripts
rtk uv run mypy src/customs_rag
rtk npm --prefix frontend ci
rtk npm --prefix frontend test -- --run
rtk npm --prefix frontend run lint
rtk npm --prefix frontend run typecheck
rtk npm --prefix frontend run build
rtk npm --prefix frontend run test:e2e
rtk uv run customs-rag doctor
rtk uv run customs-rag eval
```

- [ ] **Step 6: Independent review, commit, push, and remote verification**

Have separate reviewers check specification compliance and code quality. Fix every critical/important finding with a regression test, rerun Step 4, commit intentionally, push `HEAD:main` to `git@github.com:johnsonjsyuen/australian-customs-rag.git`, and verify the remote main SHA and clean worktree.
