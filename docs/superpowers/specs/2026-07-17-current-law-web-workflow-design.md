# Current-Law Web Workflow Design

## Goal

Remove the web application's research-date picker and all browser-side date
selection/restoration behavior. Every web research turn must use the current
law in force on the API server's local calendar date.

The CLI and MCP interfaces retain their existing historical `as_of` options.

## Architecture

The web client submits only the question when it creates a turn. The API server
assigns its local calendar date at the turn-creation boundary and persists that
date on the turn before retrieval begins.

Persisting the resolved date remains necessary even though it is not
user-selectable. It gives retrieval, prompt construction, streaming events,
saved answers, and audit history one authoritative date for the turn. Existing
effective-date filtering and post-1 July 2026 tariff overlay behavior continue
to consume that persisted date unchanged.

## Web Client

- Remove the **Research date** input and explanatory copy from the composer.
- Remove the component state and conversation-switch effect used to initialize
  and restore selected dates.
- Change question submission and `ResearchApi.createTurn` to accept only the
  conversation ID and question.
- Send `{ "question": "..." }` from `HttpResearchApi`.
- Remove active and persisted `As at ...` badges from the conversation UI.
- Remove styling that exists only for the date picker or date badges.

The conversation and turn response types may continue exposing persisted dates
when those fields are part of the server's audit representation, but the web UI
must not use them as selectable or display state.

## API Server

The turn request model accepts only `question`; unknown fields remain rejected.
At request handling time, the server resolves `date.today()` and passes it to
`Database.start_turn`. The stored turn date remains non-null and is returned in
the turn payload for internal/audit compatibility.

Date resolution belongs to the server so browser clocks and browser time zones
cannot select a different legal date. The date is resolved once per turn and is
not recomputed during retrieval or answer generation.

## Compatibility and Scope

- Existing saved turns and messages remain readable.
- Existing database columns and date payload fields are retained; no migration
  is required.
- CLI commands, MCP tools, retrieval service methods, and their historical-date
  tests remain unchanged.
- A web request that includes `as_of` is rejected as an extra field, ensuring
  the web endpoint has no hidden historical-date capability.

## Error Handling

Question validation, conflict handling, turn cancellation, and streaming error
behavior stay unchanged. Because the server always supplies a valid `date`, the
web client no longer blocks submission on date-input validity.

## Testing

- Frontend component tests assert that no research-date control or `As at ...`
  badge is rendered and that submission calls `createTurn` without a date.
- Frontend API tests assert that the turn request body contains only `question`.
- API tests freeze or inject the server date as appropriate and assert that the
  created turn persists today's date; they also assert that client-supplied
  `as_of` is rejected.
- Browser workflow tests stop filling a date and assert date-free POST bodies.
- Run frontend unit tests, frontend build/type checking, relevant Python API
  tests, and the complete test suites before publishing.

