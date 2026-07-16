from __future__ import annotations

import asyncio
import json
import warnings
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from threading import Event as ThreadEvent

import pymupdf
import pytest
from fastapi.testclient import TestClient

from customs_rag.api import TurnSupervisor, create_app, warn_if_untrusted_bind
from customs_rag.codex_runner import CodexCancelledError, RunnerEvent
from customs_rag.database import Database
from customs_rag.index import RankedChunk, SearchFilters
from customs_rag.models import (
    AnswerCitation,
    EnrichedCitation,
    PdfAlignment,
    PromptContext,
    ProvisionRecord,
)
from customs_rag.repository import CorpusRepository
from customs_rag.service import RetrievalService
from customs_rag.settings import Settings

RESEARCH_DATE = date(2026, 7, 1)
RESEARCH_DATE_TEXT = RESEARCH_DATE.isoformat()


class FakeStore:
    def __init__(self, chunk_id: str) -> None:
        self.chunk_id = chunk_id
        self.search_calls: list[tuple[str, SearchFilters, int]] = []

    def build(self, records: object, metadata: object) -> None:
        del records, metadata

    def search(self, query: str, filters: SearchFilters, limit: int) -> list[RankedChunk]:
        self.search_calls.append((query, filters, limit))
        return [RankedChunk(self.chunk_id, 0.95)]


class RejectingOwnerStore(FakeStore):
    @contextmanager
    def claim_owner(self, role: str) -> Iterator[None]:
        assert role == "server"
        raise RuntimeError("embedded index already owned")
        yield


class FakeRunner:
    def __init__(self, *, citation_quote: str = "may grant an authority") -> None:
        self.sessions: list[str | None] = []
        self.questions: list[str] = []
        self.contexts: list[PromptContext] = []
        self.cancelled: list[str] = []
        self.citation_quote = citation_quote

    async def run(
        self,
        question: str,
        context: PromptContext,
        session_id: str | None,
    ) -> AsyncIterator[RunnerEvent]:
        self.questions.append(question)
        self.contexts.append(context)
        self.sessions.append(session_id)
        chunk_id = next(iter(context.allowed_chunk_ids))
        yield RunnerEvent(
            type="status",
            payload={"run_id": "fake-run", "event": "process.started"},
        )
        yield RunnerEvent(
            type="delta",
            payload={"run_id": "fake-run", "text": "The Collector "},
        )
        yield RunnerEvent(
            type="complete",
            payload={
                "run_id": "fake-run",
                "session_id": "codex-session-1",
                "answer": {
                    "answer_markdown": "The Collector may grant an authority.",
                    "citations": [
                        {
                            "chunk_id": chunk_id,
                            "label": "Customs Act 1901 s 71AAAI",
                            "quote": self.citation_quote,
                            "note": None,
                        }
                    ],
                    "warnings": [],
                    "cannot_answer": False,
                },
            },
        )

    async def cancel(self, run_id: str) -> bool:
        self.cancelled.append(run_id)
        return True


class SlowRunner(FakeRunner):
    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def run(
        self,
        question: str,
        context: PromptContext,
        session_id: str | None,
    ) -> AsyncIterator[RunnerEvent]:
        del question, context
        self.sessions.append(session_id)
        self.started.set()
        yield RunnerEvent(
            type="status",
            payload={"run_id": "slow-run", "event": "process.started"},
        )
        await self.release.wait()
        if self.cancelled:
            raise CodexCancelledError("cancelled")

    async def cancel(self, run_id: str) -> bool:
        self.cancelled.append(run_id)
        self.release.set()
        return True


class CompletedRunner(FakeRunner):
    def __init__(self) -> None:
        super().__init__()
        self.finished = asyncio.Event()

    async def run(
        self,
        question: str,
        context: PromptContext,
        session_id: str | None,
    ) -> AsyncIterator[RunnerEvent]:
        async for event in super().run(question, context, session_id):
            yield event
        self.finished.set()

    async def cancel(self, run_id: str) -> bool:
        self.cancelled.append(run_id)
        return False


class FailingRunner(FakeRunner):
    async def run(
        self,
        question: str,
        context: PromptContext,
        session_id: str | None,
    ) -> AsyncIterator[RunnerEvent]:
        del question, context, session_id
        yield RunnerEvent(
            type="status",
            payload={"run_id": "failing-run", "event": "process.started"},
        )
        yield RunnerEvent(
            type="delta",
            payload={"run_id": "failing-run", "text": "Partial answer"},
        )
        raise RuntimeError("injected Codex failure")


@dataclass
class Harness:
    settings: Settings
    database: Database
    repository: CorpusRepository
    retrieval: RetrievalService
    runner: FakeRunner
    source_id: str
    chunk_id: str
    pdf_bytes: bytes


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    settings = Settings.from_root(tmp_path)
    pdf_path = settings.root / "corpus/raw/customs-act-v1.pdf"
    pdf_path.parent.mkdir(parents=True)
    document = pymupdf.open()
    first_page = document.new_page()
    first_page.insert_text((72, 100), "71AAAI Authority to deal")
    second_page = document.new_page()
    second_page.insert_text(
        (72, 100),
        "The Collector may grant an authority to deal with the goods.",
    )
    pdf_bytes = document.tobytes()
    document.close()
    pdf_path.write_bytes(pdf_bytes)
    docx_path = settings.root / "corpus/raw/customs-act-v1.docx"
    docx_path.write_bytes(b"docx")
    settings.frontend_dist_path.mkdir(parents=True)
    (settings.frontend_dist_path / "index.html").write_text(
        "<html><body>Customs RAG app</body></html>", encoding="utf-8"
    )
    assets = settings.frontend_dist_path / "assets"
    assets.mkdir()
    (assets / "app.js").write_text("console.log('app')", encoding="utf-8")
    settings.manifest_path.write_text('{"schema_version":1}', encoding="utf-8")
    settings.answer_schema_path.parent.mkdir(parents=True, exist_ok=True)
    settings.answer_schema_path.write_text("{}", encoding="utf-8")

    record = ProvisionRecord.from_text(
        title="Customs Act 1901",
        title_id="C1901A00006",
        register_id="C2026C00161",
        compilation_number="C61",
        compilation_date=date(2026, 3, 28),
        volume=1,
        provision="71AAAI",
        heading="Authority to deal",
        source_text="The Collector may grant an authority to deal with the goods.",
        source_docx="corpus/raw/customs-act-v1.docx",
        source_pdf="corpus/raw/customs-act-v1.pdf",
        source_url="https://www.legislation.gov.au/C1901A00006",
        effective_from=date(2026, 3, 28),
    )
    alignment = PdfAlignment(
        chunk_id=record.chunk_id,
        source_pdf=record.source_pdf or "",
        pdf_page_start=2,
        pdf_page_end=2,
        highlight_quote="may grant an authority",
        alignment_confidence=0.99,
    )
    settings.normalized_path.parent.mkdir(parents=True)
    settings.normalized_path.write_text(record.model_dump_json() + "\n", encoding="utf-8")
    settings.alignment_path.write_text(alignment.model_dump_json() + "\n", encoding="utf-8")
    settings.report_path.write_text("{}", encoding="utf-8")
    settings.index_metadata_path.parent.mkdir(parents=True, exist_ok=True)
    settings.index_metadata_path.write_text("{}", encoding="utf-8")

    repository = CorpusRepository([record], [alignment])
    retrieval = RetrievalService(repository, FakeStore(record.chunk_id))
    database = Database(settings.database_path)
    database.migrate()
    runner = FakeRunner()
    return Harness(
        settings=settings,
        database=database,
        repository=repository,
        retrieval=retrieval,
        runner=runner,
        source_id=repository.list_sources()[0].source_id,
        chunk_id=record.chunk_id,
        pdf_bytes=pdf_bytes,
    )


@pytest.fixture
def client(harness: Harness) -> Iterator[TestClient]:
    app = create_app(
        harness.settings,
        database=harness.database,
        retrieval=harness.retrieval,
        runner=harness.runner,
    )
    with TestClient(app) as test_client:
        yield test_client


def test_conversation_turn_stream_replay_and_persistence(
    client: TestClient, harness: Harness
) -> None:
    conversation = client.post("/api/conversations", json={"title": "Valuation"}).json()
    question = "When may an authority be granted if the date is 2024-01-01?"
    turn_response = client.post(
        f"/api/conversations/{conversation['id']}/turns",
        json={"question": question, "as_of": RESEARCH_DATE_TEXT},
    )
    assert turn_response.status_code == 202
    turn = turn_response.json()
    assert turn["as_of"] == RESEARCH_DATE_TEXT
    assert harness.database.get_turn(turn["id"]).as_of == RESEARCH_DATE

    events = _read_sse(client, f"/api/turns/{turn['id']}/events")

    assert [event["event"] for event in events] == [
        "retrieval",
        "status",
        "delta",
        "citation",
        "complete",
    ]
    retrieval_event = json.loads(events[0]["data"])
    assert retrieval_event["as_of"] == RESEARCH_DATE_TEXT
    assert events[-1]["id"] == "5"
    replay = _read_sse(
        client,
        f"/api/turns/{turn['id']}/events",
        last_event_id="2",
    )
    assert [event["id"] for event in replay] == ["3", "4", "5"]

    messages = client.get(f"/api/conversations/{conversation['id']}/messages").json()
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert messages[1]["content"] == "The Collector may grant an authority."
    assert messages[1]["citations"][0]["pdf_page_start"] == 2
    assert messages[1]["structured_payload"]["research_date"] == RESEARCH_DATE_TEXT
    loaded = harness.database.get_conversation(conversation["id"])
    assert loaded.codex_session_id == "codex-session-1"
    assert loaded.last_as_of == RESEARCH_DATE
    assert client.get(f"/api/conversations/{conversation['id']}").json()[
        "last_as_of"
    ] == RESEARCH_DATE_TEXT
    store = harness.retrieval.store
    assert isinstance(store, FakeStore)
    assert store.search_calls[0][0] == question
    assert store.search_calls[0][1].as_of == RESEARCH_DATE
    assert harness.runner.questions == [question]
    assert harness.runner.contexts[0].research_date == RESEARCH_DATE


def test_turn_request_requires_a_structured_research_date(client: TestClient) -> None:
    conversation = client.post("/api/conversations", json={"title": "Date required"}).json()

    response = client.post(
        f"/api/conversations/{conversation['id']}/turns",
        json={"question": "What applies?"},
    )

    assert response.status_code == 422
    assert "as_of" in response.json()["detail"]


def test_answer_quote_refines_a_stale_chunk_alignment_to_the_actual_pdf_page(
    harness: Harness,
) -> None:
    record = harness.repository.get_chunk(harness.chunk_id)
    assert record is not None
    stale_alignment = PdfAlignment(
        chunk_id=record.chunk_id,
        source_pdf=record.source_pdf or "",
        pdf_page_start=1,
        pdf_page_end=1,
        highlight_quote="71AAAI Authority to deal",
        alignment_confidence=0.99,
    )
    retrieval = RetrievalService(
        CorpusRepository([record], [stale_alignment]),
        FakeStore(record.chunk_id),
    )
    app = create_app(
        harness.settings,
        database=harness.database,
        retrieval=retrieval,
        runner=harness.runner,
    )

    with TestClient(app) as client:
        conversation = client.post(
            "/api/conversations", json={"title": "Quote-specific mapping"}
        ).json()
        turn = client.post(
            f"/api/conversations/{conversation['id']}/turns",
            json={
                "question": "When may an authority be granted?",
                "as_of": RESEARCH_DATE_TEXT,
            },
        ).json()
        _read_sse(client, f"/api/turns/{turn['id']}/events")
        messages = client.get(
            f"/api/conversations/{conversation['id']}/messages"
        ).json()

    citation = messages[-1]["citations"][0]
    assert citation["pdf_page_start"] == 2
    assert citation["pdf_page_end"] == 2
    assert citation["highlight_quote"] == "may grant an authority"


def test_unmatched_answer_quote_falls_back_without_reusing_the_sidecar_quote(
    harness: Harness,
) -> None:
    pdf_path = harness.settings.root / "corpus/raw/customs-act-v1.pdf"
    document = pymupdf.open()
    document.new_page().insert_text((72, 100), "71AAAI Authority to deal")
    pdf_path.write_bytes(document.tobytes())
    document.close()
    record = harness.repository.get_chunk(harness.chunk_id)
    assert record is not None
    stale_alignment = PdfAlignment(
        chunk_id=record.chunk_id,
        source_pdf=record.source_pdf or "",
        pdf_page_start=1,
        pdf_page_end=1,
        highlight_quote="71AAAI Authority to deal",
        alignment_confidence=0.99,
    )
    retrieval = RetrievalService(
        CorpusRepository([record], [stale_alignment]),
        FakeStore(record.chunk_id),
    )
    app = create_app(
        harness.settings,
        database=harness.database,
        retrieval=retrieval,
        runner=harness.runner,
    )

    with TestClient(app) as client:
        conversation = client.post(
            "/api/conversations", json={"title": "Quote fallback"}
        ).json()
        turn = client.post(
            f"/api/conversations/{conversation['id']}/turns",
            json={
                "question": "When may an authority be granted?",
                "as_of": RESEARCH_DATE_TEXT,
            },
        ).json()
        _read_sse(client, f"/api/turns/{turn['id']}/events")
        messages = client.get(
            f"/api/conversations/{conversation['id']}/messages"
        ).json()

    citation = messages[-1]["citations"][0]
    assert citation["pdf_page_start"] == 1
    assert citation["pdf_page_end"] == 1
    assert citation["highlight_quote"] == "may grant an authority"


def test_answer_quote_absent_from_cited_chunk_fails_the_turn(
    harness: Harness,
) -> None:
    runner = FakeRunner(citation_quote="text not contained in the cited chunk")
    app = create_app(
        harness.settings,
        database=harness.database,
        retrieval=harness.retrieval,
        runner=runner,
    )

    with TestClient(app) as client:
        conversation = client.post(
            "/api/conversations", json={"title": "Unsupported citation"}
        ).json()
        turn = client.post(
            f"/api/conversations/{conversation['id']}/turns",
            json={
                "question": "When may an authority be granted?",
                "as_of": RESEARCH_DATE_TEXT,
            },
        ).json()
        events = _read_sse(client, f"/api/turns/{turn['id']}/events")

    assert events[-1]["event"] == "error"
    assert "not present in cited chunk" in json.loads(events[-1]["data"])["message"]


def test_startup_recovers_turns_only_after_index_owner_is_acquired(
    harness: Harness,
) -> None:
    conversation = harness.database.create_conversation("Restart recovery")
    turn = harness.database.start_turn(
        conversation.id, "Interrupted question", RESEARCH_DATE
    )
    app = create_app(
        harness.settings,
        database=harness.database,
        retrieval=harness.retrieval,
        runner=harness.runner,
    )

    assert harness.database.get_turn(turn.id).state == "running"
    with TestClient(app):
        assert harness.database.get_turn(turn.id).state == "failed"


def test_losing_server_owner_claim_does_not_recover_live_turns(
    harness: Harness,
) -> None:
    conversation = harness.database.create_conversation("Live server")
    turn = harness.database.start_turn(conversation.id, "Still running", RESEARCH_DATE)
    retrieval = RetrievalService(
        harness.repository,
        RejectingOwnerStore(harness.chunk_id),
    )
    app = create_app(
        harness.settings,
        database=harness.database,
        retrieval=retrieval,
        runner=harness.runner,
    )

    with (
        pytest.raises(RuntimeError, match="already owned"),
        TestClient(app),
    ):
        pass

    assert harness.database.get_turn(turn.id).state == "running"


@pytest.mark.asyncio
async def test_supervisor_fails_a_started_legacy_turn_without_a_research_date(
    harness: Harness,
) -> None:
    conversation = harness.database.create_conversation("Legacy turn")
    turn = harness.database.start_turn(conversation.id, "Question", RESEARCH_DATE)
    harness.database._connection.execute(
        "UPDATE turns SET as_of_date = NULL WHERE id = ?",
        (turn.id,),
    )
    supervisor = TurnSupervisor(
        harness.database,
        harness.retrieval,
        harness.runner,
    )

    supervisor.start(turn.id, "Question")
    task = supervisor._active[turn.id].task
    await task

    failed = harness.database.get_turn(turn.id)
    assert failed.state == "failed"
    assert failed.error is not None
    assert "persisted research date" in failed.error
    store = harness.retrieval.store
    assert isinstance(store, FakeStore)
    assert store.search_calls == []
    assert harness.runner.contexts == []


def test_conversation_crud_document_state_chunks_and_sources(
    client: TestClient, harness: Harness
) -> None:
    created = client.post("/api/conversations", json={"title": " Entry "}).json()
    assert created["title"] == "Entry"
    assert client.get("/api/conversations").json()[0]["id"] == created["id"]
    assert client.get(f"/api/conversations/{created['id']}").status_code == 200

    renamed = client.patch(
        f"/api/conversations/{created['id']}", json={"title": "Classification"}
    ).json()
    assert renamed["title"] == "Classification"

    state = client.put(
        f"/api/conversations/{created['id']}/document-state",
        json={
            "source_id": harness.source_id,
            "page": 2,
            "zoom": 1.25,
            "split_ratio": 0.43,
        },
    ).json()
    assert state["source_id"] == harness.source_id
    assert client.get(f"/api/conversations/{created['id']}/document-state").json()["page"] == 2

    sources = client.get("/api/sources").json()
    assert sources[0]["source_id"] == harness.source_id
    chunk = client.get(f"/api/chunks/{harness.chunk_id}").json()
    assert chunk["record"]["provision"] == "71AAAI"
    assert chunk["alignment"]["pdf_page_start"] == 2

    assert client.delete(f"/api/conversations/{created['id']}").status_code == 204
    assert client.get(f"/api/conversations/{created['id']}").status_code == 404


def test_pdf_route_supports_full_single_ranges_and_suffixes(
    client: TestClient, harness: Harness
) -> None:
    full = client.get(f"/api/pdfs/{harness.source_id}")
    assert full.status_code == 200
    assert full.content == harness.pdf_bytes
    assert full.headers["accept-ranges"] == "bytes"

    first = client.get(f"/api/pdfs/{harness.source_id}", headers={"Range": "bytes=0-3"})
    assert first.status_code == 206
    assert first.content == harness.pdf_bytes[:4]
    assert first.headers["content-range"] == f"bytes 0-3/{len(harness.pdf_bytes)}"

    suffix = client.get(f"/api/pdfs/{harness.source_id}", headers={"Range": "bytes=-5"})
    assert suffix.status_code == 206
    assert suffix.content == harness.pdf_bytes[-5:]


@pytest.mark.parametrize(
    "range_header",
    ["past-end", "bytes=0-1,3-4", "items=0-1", "bytes=-0"],
)
def test_pdf_route_rejects_unsatisfiable_or_multiple_ranges(
    client: TestClient, harness: Harness, range_header: str
) -> None:
    if range_header == "past-end":
        start = len(harness.pdf_bytes)
        range_header = f"bytes={start}-{start + 1}"
    response = client.get(f"/api/pdfs/{harness.source_id}", headers={"Range": range_header})
    assert response.status_code == 416
    assert response.headers["content-range"] == f"bytes */{len(harness.pdf_bytes)}"
    assert response.json()["status"] == 416


def test_pdf_route_never_resolves_user_controlled_paths(
    client: TestClient,
) -> None:
    assert client.get("/api/pdfs/not-in-the-manifest").status_code == 404
    assert client.get("/api/pdfs/../../etc/passwd").status_code == 404
    response = client.get("/api/pdfs/%2E%2E%2F%2E%2E%2Fetc%2Fpasswd")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")


def test_problem_json_is_consistent_for_validation_not_found_and_conflict(
    client: TestClient, harness: Harness
) -> None:
    invalid = client.post("/api/conversations", json={"title": "  "})
    assert invalid.status_code == 422
    assert set(invalid.json()) == {"type", "title", "status", "detail"}
    missing = client.get("/api/conversations/missing")
    assert missing.status_code == 404
    assert set(missing.json()) == set(invalid.json())

    conversation = client.post("/api/conversations", json={"title": "One"}).json()
    turn = harness.database.start_turn(conversation["id"], "First", RESEARCH_DATE)
    conflict = client.post(
        f"/api/conversations/{conversation['id']}/turns",
        json={"question": "Second", "as_of": RESEARCH_DATE_TEXT},
    )
    assert conflict.status_code == 409
    assert conflict.json()["status"] == 409
    harness.database.cancel_turn(turn.id)


def test_explicit_cancellation_is_immediate_and_persisted(harness: Harness) -> None:
    runner = SlowRunner()
    app = create_app(
        harness.settings,
        database=harness.database,
        retrieval=harness.retrieval,
        runner=runner,
    )
    with TestClient(app) as client:
        conversation = client.post("/api/conversations", json={"title": "Cancel"}).json()
        turn = client.post(
            f"/api/conversations/{conversation['id']}/turns",
            json={"question": "Long question", "as_of": RESEARCH_DATE_TEXT},
        ).json()
        response = client.delete(f"/api/turns/{turn['id']}")
        assert response.status_code == 204
        events = _read_sse(client, f"/api/turns/{turn['id']}/events")

    assert runner.cancelled == ["slow-run"]
    assert events[-1]["event"] == "cancelled"
    assert harness.database.get_turn(turn["id"]).state == "cancelled"


@pytest.mark.asyncio
async def test_cancellation_after_runner_completion_stops_blocked_enrichment(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = CompletedRunner()
    supervisor = TurnSupervisor(
        harness.database,
        harness.retrieval,
        runner,
    )
    enrichment_started = ThreadEvent()
    release_enrichment = ThreadEvent()
    enrichment_finished = ThreadEvent()
    original_enrich = supervisor._enrich_citations

    def blocking_enrichment(
        citations: list[AnswerCitation],
    ) -> list[EnrichedCitation]:
        enrichment_started.set()
        try:
            if not release_enrichment.wait(timeout=2):
                raise TimeoutError("test did not release citation enrichment")
            return original_enrich(citations)
        finally:
            enrichment_finished.set()

    monkeypatch.setattr(supervisor, "_enrich_citations", blocking_enrichment)
    conversation = harness.database.create_conversation("Cancel enrichment")
    turn = harness.database.start_turn(conversation.id, "Question", RESEARCH_DATE)
    supervisor.start(turn.id, "Question")
    runtime_task = supervisor._active[turn.id].task

    try:
        assert await asyncio.to_thread(enrichment_started.wait, 1)
        assert runner.finished.is_set()

        await supervisor.cancel(turn.id)
        with pytest.raises(asyncio.CancelledError):
            await runtime_task

        assert harness.database.get_turn(turn.id).state == "cancelled"
        release_enrichment.set()
        assert await asyncio.to_thread(enrichment_finished.wait, 1)
        await asyncio.sleep(0)

        event_types = [
            event.event_type
            for event in harness.database.list_turn_events(turn.id)
        ]
        assert "citation" not in event_types
        assert "complete" not in event_types
    finally:
        release_enrichment.set()
        await supervisor.shutdown()


def test_runner_failure_persists_partial_text_and_terminal_error(
    harness: Harness,
) -> None:
    app = create_app(
        harness.settings,
        database=harness.database,
        retrieval=harness.retrieval,
        runner=FailingRunner(),
    )
    with TestClient(app) as client:
        conversation = client.post("/api/conversations", json={"title": "Failure"}).json()
        turn = client.post(
            f"/api/conversations/{conversation['id']}/turns",
            json={"question": "Question", "as_of": RESEARCH_DATE_TEXT},
        ).json()
        events = _read_sse(client, f"/api/turns/{turn['id']}/events")
        messages = client.get(f"/api/conversations/{conversation['id']}/messages").json()

    assert events[-1]["event"] == "error"
    assert json.loads(events[-1]["data"])["message"] == "injected Codex failure"
    assert messages[-1]["failed"] is True
    assert messages[-1]["content"] == "Partial answer"


def test_sse_rejects_invalid_last_event_id_with_problem_json(
    client: TestClient,
) -> None:
    conversation = client.post("/api/conversations", json={"title": "Replay"}).json()
    turn = client.post(
        f"/api/conversations/{conversation['id']}/turns",
        json={"question": "Question", "as_of": RESEARCH_DATE_TEXT},
    ).json()

    response = client.get(
        f"/api/turns/{turn['id']}/events",
        headers={"Last-Event-ID": "not-an-integer"},
    )

    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/problem+json")


class FakeTimer:
    def __init__(self, callback: Callable[[], None]) -> None:
        self.callback = callback
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        if not self.cancelled:
            self.callback()


class FakeClock:
    def __init__(self) -> None:
        self.delays: list[float] = []
        self.timers: list[FakeTimer] = []

    def call_later(self, delay: float, callback: Callable[[], None]) -> FakeTimer:
        self.delays.append(delay)
        timer = FakeTimer(callback)
        self.timers.append(timer)
        return timer


@pytest.mark.asyncio
async def test_disconnect_grace_cancels_after_30_seconds_and_reconnect_disarms(
    harness: Harness,
) -> None:
    runner = SlowRunner()
    clock = FakeClock()
    supervisor = TurnSupervisor(
        harness.database,
        harness.retrieval,
        runner,
        schedule=clock.call_later,
    )
    conversation = harness.database.create_conversation("Grace")
    first = harness.database.start_turn(conversation.id, "Question", RESEARCH_DATE)
    supervisor.start(first.id, "Question")
    await runner.started.wait()

    supervisor.connect(first.id)
    supervisor.disconnect(first.id)
    assert clock.delays == [30.0]
    supervisor.connect(first.id)
    clock.timers[0].fire()
    await asyncio.sleep(0)
    assert runner.cancelled == []

    supervisor.disconnect(first.id)
    clock.timers[1].fire()
    for _ in range(3):
        await asyncio.sleep(0)
    assert runner.cancelled == ["slow-run"]
    assert harness.database.get_turn(first.id).state == "cancelled"
    await supervisor.shutdown()


@pytest.mark.asyncio
async def test_event_stream_emits_heartbeat_comments(harness: Harness) -> None:
    supervisor = TurnSupervisor(
        harness.database,
        harness.retrieval,
        harness.runner,
        heartbeat_seconds=0.001,
    )
    conversation = harness.database.create_conversation("Heartbeat")
    turn = harness.database.start_turn(conversation.id, "Question", RESEARCH_DATE)
    stream = supervisor.stream_events(turn.id, after=0)

    heartbeat = await anext(stream)

    assert heartbeat == ": heartbeat\n\n"
    await stream.aclose()
    harness.database.cancel_turn(turn.id)


@pytest.mark.asyncio
async def test_terminal_event_committed_between_replay_and_state_read_is_not_lost(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supervisor = TurnSupervisor(
        harness.database,
        harness.retrieval,
        harness.runner,
    )
    conversation = harness.database.create_conversation("Terminal race")
    turn = harness.database.start_turn(conversation.id, "Question", RESEARCH_DATE)
    original_get_turn = harness.database.get_turn
    calls = 0

    def racing_get_turn(turn_id: str):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        if calls == 2:
            harness.database.cancel_turn(turn_id)
        return original_get_turn(turn_id)

    monkeypatch.setattr(harness.database, "get_turn", racing_get_turn)

    events = [event async for event in supervisor.stream_events(turn.id)]

    assert any("event: cancelled" in event for event in events)


@pytest.mark.asyncio
async def test_heartbeat_does_not_hold_notification_lock_while_yielded(
    harness: Harness,
) -> None:
    supervisor = TurnSupervisor(
        harness.database,
        harness.retrieval,
        harness.runner,
        heartbeat_seconds=0.001,
    )
    conversation = harness.database.create_conversation("Heartbeat lock")
    turn = harness.database.start_turn(conversation.id, "Question", RESEARCH_DATE)
    stream = supervisor.stream_events(turn.id)

    assert await anext(stream) == ": heartbeat\n\n"
    await asyncio.wait_for(supervisor._notify(turn.id), timeout=0.05)

    await stream.aclose()
    harness.database.cancel_turn(turn.id)


def test_health_degrades_and_spa_fallback_never_captures_api(
    client: TestClient, harness: Harness
) -> None:
    healthy = client.get("/api/health")
    assert healthy.status_code == 200
    assert healthy.json()["status"] == "ok"
    assert client.get("/research/conversation-1").text.startswith("<html>")
    assert client.get("/assets/app.js").status_code == 200
    assert client.get("/api/not-a-route").status_code == 404
    assert (
        client.get("/api/not-a-route")
        .headers["content-type"]
        .startswith("application/problem+json")
    )

    harness.settings.normalized_path.unlink()
    degraded = client.get("/api/health")
    assert degraded.status_code == 503
    assert degraded.json()["status"] == "degraded"
    assert degraded.json()["checks"]["normalized_corpus"] is False


def test_non_loopback_bind_emits_no_authentication_warning() -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        warn_if_untrusted_bind("0.0.0.0")
        warn_if_untrusted_bind("127.0.0.1")

    assert len(caught) == 1
    assert "no authentication" in str(caught[0].message).casefold()


def _read_sse(
    client: TestClient, path: str, last_event_id: str | None = None
) -> list[dict[str, str]]:
    headers = {"Last-Event-ID": last_event_id} if last_event_id is not None else {}
    response = client.get(path, headers=headers)
    assert response.status_code == 200
    events: list[dict[str, str]] = []
    for block in response.text.split("\n\n"):
        lines = [line for line in block.splitlines() if line and not line.startswith(":")]
        if not lines:
            continue
        parsed: dict[str, str] = {}
        for line in lines:
            key, value = line.split(":", 1)
            parsed[key] = value.strip()
        if "data" in parsed:
            json.loads(parsed["data"])
        events.append(parsed)
    return events
