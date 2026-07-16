# Current-Law Web Workflow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove all web research-date selection and display behavior so every web turn uses the API server's current local calendar date.

**Architecture:** The React client sends only a question. The FastAPI turn endpoint resolves an injected `today()` callable once, persists that date on the turn, and leaves the existing retrieval/prompt/audit pipeline unchanged. CLI and MCP historical-date interfaces remain untouched.

**Tech Stack:** Python 3.12, FastAPI, Pydantic, pytest, React 19, TypeScript, Vitest, Testing Library, Playwright, Vite

---

## File Map

- `src/customs_rag/api.py`: own current-date resolution at the web turn boundary.
- `tests/test_api.py`: verify date-free requests, server-owned dates, and rejection of hidden `as_of` input.
- `frontend/src/api.ts`: send question-only turn requests.
- `frontend/src/types.ts`: remove the date parameter from the web API interface.
- `frontend/src/api.test.ts`: lock the question-only HTTP contract.
- `frontend/src/App.tsx`: remove transient research-date state propagation.
- `frontend/src/components/ConversationPane.tsx`: remove picker, badges, formatting helpers, and date-dependent submission.
- `frontend/src/styles.css`: remove picker/badge-only styles.
- `frontend/src/App.test.tsx`: verify date-free submission and absence of date UI.
- `frontend/e2e/research-workspace.spec.ts`: verify the mocked browser workflow posts only a question and shows no date UI.
- `frontend/e2e/live-research-workflow.spec.ts`: update live acceptance expectations for current-only turns.
- `scripts/real_workflow.py`: remove the historical date option from the web API acceptance client.
- `tests/test_real_workflow.py`: verify the acceptance client posts only a question and checks the server-owned date.
- `README.md`: document server-selected current-law web behavior.
- `frontend/dist/`: regenerate the checked-in production bundle.

### Task 1: Make the web API own the current date

**Files:**
- Modify: `tests/test_api.py`
- Modify: `src/customs_rag/api.py`

- [ ] **Step 1: Write the failing API tests**

Change the shared app fixture and every direct `create_app` call in this file to inject a deterministic clock:

```python
app = create_app(
    harness.settings,
    database=harness.database,
    retrieval=harness.retrieval,
    runner=harness.runner,
    today=lambda: RESEARCH_DATE,
)
```

Post new turns without `as_of`, keep the existing assertions that the turn,
retrieval filter, prompt context, and persisted answer use `RESEARCH_DATE`, and
replace the old required-date test with:

```python
def test_turn_request_rejects_client_supplied_research_date(client: TestClient) -> None:
    conversation = client.post("/api/conversations", json={"title": "Current law"}).json()

    response = client.post(
        f"/api/conversations/{conversation['id']}/turns",
        json={"question": "What applies?", "as_of": RESEARCH_DATE_TEXT},
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["type"] == "extra_forbidden"
```

- [ ] **Step 2: Run the focused tests and verify RED**

Run: `rtk uv run pytest tests/test_api.py::test_conversation_turn_stream_replay_and_persistence tests/test_api.py::test_turn_request_rejects_client_supplied_research_date -q`

Expected: FAIL because `create_app` has no `today` parameter and `_TurnBody` still requires `as_of`.

- [ ] **Step 3: Implement server-owned date resolution**

Replace `_TurnBody` with:

```python
class _TurnBody(_RequestModel):
    question: NonEmptyText
```

Extend the `create_app` signature to:

```python
def create_app(
    settings: Settings,
    database: Database | None = None,
    retrieval: RetrievalService | None = None,
    runner: CodexRunner | None = None,
    today: Callable[[], date] = date.today,
) -> FastAPI:
```

Replace the route-registration call with:

```python
_register_routes(
    app,
    settings,
    active_database,
    retrieval,
    supervisor,
    sources,
    today,
)
```

Add `today: Callable[[], date]` as the final `_register_routes` parameter, then
replace the turn creation statement with:

```python
turn = database.start_turn(conversation_id, body.question, today())
```

- [ ] **Step 4: Run the API tests and verify GREEN**

Run: `rtk uv run pytest tests/test_api.py -q`

Expected: all API tests pass with no warnings or failures.

- [ ] **Step 5: Commit the API boundary change**

```bash
git add src/customs_rag/api.py tests/test_api.py
git commit -m "feat: use current date for web research turns"
```

### Task 2: Remove the date from the browser API contract

**Files:**
- Modify: `frontend/src/api.test.ts`
- Modify: `frontend/src/api.ts`
- Modify: `frontend/src/types.ts`

- [ ] **Step 1: Write the failing HTTP contract test**

Rename the API test and call the date-free interface:

```typescript
it("posts only the question when it creates a turn", async () => {
  const fetchMock = vi.fn<typeof fetch>();
  fetchMock.mockResolvedValue(new Response(JSON.stringify({
    id: "turn-1",
    conversation_id: "conversation-1",
    state: "running",
    child_pid: null,
    error: null,
    as_of: "2026-07-01",
    created_at: "2026-07-17T00:00:01Z",
    updated_at: "2026-07-17T00:00:01Z",
  }), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  }));
  vi.stubGlobal("fetch", fetchMock);

  const api = new HttpResearchApi();
  await api.createTurn("conversation-1", "What law applies now?");

  expect(fetchMock).toHaveBeenCalledOnce();
  const [, request] = fetchMock.mock.calls[0];
  expect(request).toMatchObject({
    method: "POST",
    body: JSON.stringify({ question: "What law applies now?" }),
  });
});
```

- [ ] **Step 2: Run the focused test and verify RED**

Run: `cd frontend && rtk npm test -- --run src/api.test.ts`

Expected: FAIL at TypeScript transform or runtime because `createTurn` still requires and serializes `asOf`.

- [ ] **Step 3: Implement the date-free client API**

Use this signature in `HttpResearchApi` and `ResearchApi`:

```typescript
createTurn(conversationId: string, question: string) {
  return this.request<Turn>(
    `/api/conversations/${encodeURIComponent(conversationId)}/turns`,
    { method: "POST", body: JSON.stringify({ question }) },
  );
}
```

```typescript
createTurn(conversationId: string, question: string): Promise<Turn>;
```

- [ ] **Step 4: Run the focused test and typecheck**

Run: `cd frontend && rtk npm test -- --run src/api.test.ts`

Expected: the API test passes.

Run: `cd frontend && rtk npm run typecheck`

Expected: FAIL only at remaining application/fake call sites that still pass or require `asOf`, proving the contract change is propagated by Task 3.

- [ ] **Step 5: Commit the client contract change**

```bash
git add frontend/src/api.ts frontend/src/api.test.ts frontend/src/types.ts
git commit -m "refactor: remove web research date parameter"
```

### Task 3: Remove research-date controls and badges

**Files:**
- Modify: `frontend/src/App.test.tsx`
- Modify: `frontend/src/App.tsx`
- Modify: `frontend/src/components/ConversationPane.tsx`
- Modify: `frontend/src/styles.css`

- [ ] **Step 1: Write the failing component behavior tests**

Change `FakeApi.createdTurns` and its method to record no date:

```typescript
createdTurns: Array<{ conversationId: string; question: string }> = [];

async createTurn(id: string, question: string): Promise<Turn> {
  this.createdTurns.push({ conversationId: id, question });
  this.messages.set(id, [
    ...(this.messages.get(id) ?? []),
    message({ id: `user-${question}`, conversation_id: id, role: "user", content: question }),
  ]);
  return {
    id: "turn-1",
    conversation_id: id,
    state: "running",
    child_pid: null,
    error: null,
    as_of: "2026-07-01",
    created_at: "2026-07-17T00:00:01Z",
    updated_at: "2026-07-17T00:00:01Z",
  };
}
```

Replace the picker/restoration/badge tests with:

```typescript
it("submits a current-law question without date controls", async () => {
  const api = new FakeApi();
  const user = userEvent.setup();
  renderApp(api);
  await screen.findByText("An existing grounded answer.");

  expect(screen.queryByLabelText("Research date")).not.toBeInTheDocument();
  await user.type(screen.getByLabelText("Ask about customs law"), "What law applies now?");
  await user.click(screen.getByRole("button", { name: "Send" }));

  expect(api.createdTurns).toEqual([{
    conversationId: conversation.id,
    question: "What law applies now?",
  }]);
});

it("does not display persisted research-date badges", async () => {
  const api = new FakeApi();
  api.messages.set(conversation.id, [message({
    structured_payload: { research_date: "2026-07-01" },
  })]);
  renderApp(api);

  expect(await screen.findByText("An existing grounded answer.")).toBeVisible();
  expect(screen.queryByText(/As at 1 July 2026/)).not.toBeInTheDocument();
});
```

- [ ] **Step 2: Run the focused component tests and verify RED**

Run: `cd frontend && rtk npm test -- --run src/App.test.tsx`

Expected: FAIL because the date picker and badges are still rendered and submission still requires a date.

- [ ] **Step 3: Implement the minimal UI removal**

In `App.tsx`, remove `researchDate` from `TurnView`, remove its updates from turn creation/retrieval/reconnection, change `sendQuestion` to accept only `question`, and stop passing `activeResearchDate`.

In `ConversationPane.tsx`:

```typescript
onSend(question: string): Promise<void>;
```

Remove `researchDate`, its `useLayoutEffect`, the `.composer-date` block,
`activeResearchDate`, both `ResearchDateBadge` usages, `ResearchDateBadge`,
`formatResearchDate`, and `localCalendarDate`. Submit with:

```typescript
if (!value || props.active) return;
setQuestion("");
await props.onSend(value);
```

Disable Send only when the trimmed question is blank. Remove
`.research-date-badge` and all `.composer-date` rules from `styles.css`.

- [ ] **Step 4: Run component tests, API tests, and typecheck**

Run: `cd frontend && rtk npm test -- --run src/App.test.tsx src/api.test.ts`

Expected: all selected tests pass.

Run: `cd frontend && rtk npm run typecheck`

Expected: typecheck exits 0.

- [ ] **Step 5: Commit the UI removal**

```bash
git add frontend/src/App.tsx frontend/src/App.test.tsx frontend/src/components/ConversationPane.tsx frontend/src/styles.css
git commit -m "feat: remove research date from web UI"
```

### Task 4: Align browser workflows, documentation, and production assets

**Files:**
- Modify: `frontend/e2e/research-workspace.spec.ts`
- Modify: `frontend/e2e/live-research-workflow.spec.ts`
- Modify: `scripts/real_workflow.py`
- Modify: `tests/test_real_workflow.py`
- Modify: `README.md`
- Regenerate: `frontend/dist/index.html`
- Regenerate: `frontend/dist/assets/*`

- [ ] **Step 1: Update browser assertions before rebuilding**

In the mocked workflow, remove date filling and assert:

```typescript
await expect(page.getByLabel("Research date")).toHaveCount(0);
await expect.poll(() => postedTurn).toEqual({
  question: "What is an authority to deal?",
});
await expect(page.getByText(/^As at /)).toHaveCount(0);
```

In the live workflow, remove date filling and badge assertions. Assert each
captured POST equals the current-law question object and has no `as_of` key.

- [ ] **Step 2: Update the README**

Replace the picker paragraph with:

```markdown
Web research always applies the law in force on the API server's current local
calendar date. The server stores that resolved date with each turn so retrieval,
saved answers, and citations use one authoritative date.
```

Leave CLI/MCP `--as-of` examples intact.

- [ ] **Step 3: Run browser tests against the development build**

Run: `cd frontend && rtk npm run test:e2e -- research-workspace.spec.ts`

Expected: the mocked Playwright workflow passes. The live workflow remains
opt-in through `CUSTOMS_RAG_LIVE_URL` and is skipped when unset.

- [ ] **Step 4: Regenerate the checked-in frontend bundle**

Run: `cd frontend && rtk npm run build`

Expected: TypeScript and Vite build pass; `frontend/dist` contains the new hashed bundle without date-picker code.

- [ ] **Step 5: Run complete verification**

Run: `rtk uv run pytest -q`

Expected: all Python tests pass.

Run: `cd frontend && rtk npm test -- --run`

Expected: all frontend unit tests pass.

Run: `cd frontend && rtk npm run lint`

Expected: ESLint exits 0.

Run: `cd frontend && rtk npm run typecheck`

Expected: TypeScript exits 0.

Run: `cd frontend && rtk npm run test:e2e -- research-workspace.spec.ts`

Expected: the mocked browser workflow passes.

Run: `rtk git diff --check`

Expected: no whitespace errors.

- [ ] **Step 6: Commit browser/docs/build artifacts**

```bash
git add README.md frontend/e2e/research-workspace.spec.ts frontend/e2e/live-research-workflow.spec.ts frontend/dist
git commit -m "docs: describe current-law web research"
```

### Task 5: Publish, review, and merge

**Files:**
- Inspect: all feature commits and changed files

- [ ] **Step 1: Confirm feature-only scope**

Run: `rtk git diff --stat main...HEAD`

Expected: only the design, plan, API, frontend, tests, README, and generated frontend bundle are included; unrelated corpus/parser changes remain unstaged and uncommitted.

- [ ] **Step 2: Push and open a draft PR**

Push `codex/remove-web-research-date`, open a draft PR titled
`Remove research date from web app`, and include the verification commands in
the PR body.

- [ ] **Step 3: Review the PR diff and checks**

Inspect the complete PR diff, wait for required GitHub checks, and address only
issues caused by this feature.

- [ ] **Step 4: Mark ready and merge**

Mark the PR ready, merge it using the repository's permitted merge method, and
confirm `main` contains the merge result.
