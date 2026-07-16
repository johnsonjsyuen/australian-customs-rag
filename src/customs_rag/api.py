"""Persisted FastAPI and SSE surface for the local research application."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import warnings
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractContextManager, asynccontextmanager, nullcontext
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Protocol, cast

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.exceptions import HTTPException as StarletteHTTPException

from customs_rag.codex_runner import (
    CodexCancelledError,
    CodexRunner,
    RunnerEvent,
)
from customs_rag.database import (
    LATEST_DATABASE_SCHEMA_VERSION,
    ConflictError,
    ConversationRow,
    Database,
    DatabaseError,
    DocumentStateRow,
    MessageRow,
    NotFoundError,
    TurnEventRow,
    TurnRow,
)
from customs_rag.index import QdrantHybridStore
from customs_rag.models import (
    AnswerCitation,
    EnrichedCitation,
    PromptContext,
    SearchHit,
    SourceVersion,
    StructuredAnswer,
    source_id_for,
)
from customs_rag.pdf_aligner import PdfQuoteLocator
from customs_rag.repository import CorpusRepository
from customs_rag.service import RetrievalService
from customs_rag.settings import Settings

NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _ConversationBody(_RequestModel):
    title: NonEmptyText


class _TurnBody(_RequestModel):
    question: NonEmptyText


class _DocumentStateBody(_RequestModel):
    source_id: NonEmptyText
    page: int = Field(ge=1)
    zoom: float = Field(gt=0, allow_inf_nan=False)
    split_ratio: float = Field(gt=0, lt=1, allow_inf_nan=False)


class _CancelHandle(Protocol):
    def cancel(self) -> None: ...


class _Runner(Protocol):
    def run(
        self,
        question: str,
        context: PromptContext,
        session_id: str | None,
    ) -> AsyncIterator[RunnerEvent]: ...

    async def cancel(self, run_id: str) -> bool: ...


Schedule = Callable[[float, Callable[[], None]], _CancelHandle]


@dataclass
class _ActiveTurn:
    task: asyncio.Task[None]
    run_id: str | None = None
    subscribers: int = 0
    disconnect_timer: _CancelHandle | None = None


class TurnSupervisor:
    """Own background turns, persisted events, replay notifications, and cancel."""

    def __init__(
        self,
        database: Database,
        retrieval: RetrievalService,
        runner: _Runner,
        *,
        citation_locator: PdfQuoteLocator | None = None,
        disconnect_grace_seconds: float = 30.0,
        heartbeat_seconds: float = 15.0,
        schedule: Schedule | None = None,
    ) -> None:
        self.database = database
        self.retrieval = retrieval
        self.runner = runner
        self.citation_locator = citation_locator
        self.disconnect_grace_seconds = disconnect_grace_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self._schedule = schedule or _call_later
        self._active: dict[str, _ActiveTurn] = {}
        self._conditions: dict[str, asyncio.Condition] = {}
        self._scheduled_tasks: set[asyncio.Task[None]] = set()

    def start(self, turn_id: str, question: str) -> None:
        """Schedule exactly one worker for a newly persisted running turn."""

        if turn_id in self._active:
            raise ConflictError(f"turn is already supervised: {turn_id}")
        task = asyncio.create_task(self._run_turn(turn_id, question))
        self._active[turn_id] = _ActiveTurn(task=task)
        task.add_done_callback(lambda completed: self._task_done(turn_id, completed))

    def connect(self, turn_id: str) -> None:
        runtime = self._active.get(turn_id)
        if runtime is None:
            return
        runtime.subscribers += 1
        if runtime.disconnect_timer is not None:
            runtime.disconnect_timer.cancel()
            runtime.disconnect_timer = None

    def disconnect(self, turn_id: str) -> None:
        runtime = self._active.get(turn_id)
        if runtime is None:
            return
        runtime.subscribers = max(0, runtime.subscribers - 1)
        if runtime.subscribers or runtime.task.done():
            return
        if runtime.disconnect_timer is not None:
            runtime.disconnect_timer.cancel()

        def cancel_after_grace() -> None:
            task = asyncio.create_task(self._cancel_if_disconnected(turn_id))
            self._scheduled_tasks.add(task)
            task.add_done_callback(self._scheduled_tasks.discard)

        runtime.disconnect_timer = self._schedule(
            self.disconnect_grace_seconds,
            cancel_after_grace,
        )

    async def cancel(self, turn_id: str) -> None:
        """Cancel an active Codex process and persist the terminal state."""

        turn = self.database.get_turn(turn_id)
        if turn.state != "running":
            raise ConflictError(f"turn is not running: {turn_id} ({turn.state})")
        runtime = self._active.get(turn_id)
        if runtime is not None and runtime.run_id is not None:
            runner_cancelled = await self.runner.cancel(runtime.run_id)
            if not runner_cancelled and not runtime.task.done():
                runtime.task.cancel()
        elif runtime is not None:
            runtime.task.cancel()
        if self.database.get_turn(turn_id).state == "running":
            self.database.cancel_turn(turn_id)
        await self._notify(turn_id)

    async def stream_events(self, turn_id: str, *, after: int = 0) -> AsyncIterator[str]:
        """Replay stored SSE records, then wait with heartbeat comments."""

        self.database.get_turn(turn_id)
        self.connect(turn_id)
        event_number = after
        condition = self._conditions.setdefault(turn_id, asyncio.Condition())
        try:
            while True:
                events = self.database.list_turn_events(turn_id, after=event_number)
                for event in events:
                    event_number = event.event_number
                    yield _sse_event(event)
                turn = self.database.get_turn(turn_id)
                if turn.state != "running":
                    if self.database.list_turn_events(turn_id, after=event_number):
                        continue
                    return
                heartbeat_due = False
                async with condition:
                    if self.database.list_turn_events(turn_id, after=event_number):
                        continue
                    try:
                        await asyncio.wait_for(condition.wait(), timeout=self.heartbeat_seconds)
                    except TimeoutError:
                        heartbeat_due = True
                if heartbeat_due:
                    yield ": heartbeat\n\n"
        finally:
            self.disconnect(turn_id)

    async def shutdown(self) -> None:
        """Cancel all owned turns and await task cleanup."""

        turn_ids = list(self._active)
        for turn_id in turn_ids:
            try:
                if self.database.get_turn(turn_id).state == "running":
                    await self.cancel(turn_id)
            except (NotFoundError, ConflictError):
                pass
        tasks = [runtime.task for runtime in self._active.values()]
        tasks.extend(self._scheduled_tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_turn(self, turn_id: str, question: str) -> None:
        partial_text: list[str] = []
        try:
            turn = self.database.get_turn(turn_id)
            if turn.as_of is None:
                raise ValueError(f"turn {turn_id} has no persisted research date")
            conversation = self.database.get_conversation(turn.conversation_id)
            response = await asyncio.to_thread(
                self.retrieval.search,
                question,
                as_of=turn.as_of,
            )
            await self._append(
                turn_id,
                "retrieval",
                {
                    "query": response.query,
                    "as_of": turn.as_of.isoformat(),
                    "hits": [_hit_summary(hit) for hit in response.hits],
                },
            )
            emitted_warnings: set[str] = set()
            for warning in response.warnings:
                emitted_warnings.add(warning)
                await self._append(turn_id, "warning", {"message": warning})
            context = self.retrieval.build_context(
                response,
                research_date=turn.as_of,
            )
            completion: RunnerEvent | None = None
            try:
                async for event in self.runner.run(
                    question,
                    context,
                    conversation.codex_session_id,
                ):
                    if event.type == "complete":
                        completion = event
                        continue
                    if event.type == "delta":
                        text = event.payload.get("text")
                        if isinstance(text, str):
                            partial_text.append(text)
                    run_id = event.payload.get("run_id")
                    runtime = self._active.get(turn_id)
                    if runtime is not None and isinstance(run_id, str):
                        runtime.run_id = run_id
                    await self._append(turn_id, event.type, event.payload)
            finally:
                runtime = self._active.get(turn_id)
                if runtime is not None:
                    runtime.run_id = None
            if completion is None:
                raise RuntimeError("Codex runner completed without a final answer")
            await self._commit_completion(
                turn_id,
                completion,
                emitted_warnings=emitted_warnings,
                research_date=turn.as_of,
            )
        except asyncio.CancelledError:
            if _turn_is_running(self.database, turn_id):
                self.database.cancel_turn(turn_id)
                await self._notify(turn_id)
            raise
        except CodexCancelledError:
            if _turn_is_running(self.database, turn_id):
                self.database.cancel_turn(turn_id)
                await self._notify(turn_id)
        except Exception as error:
            if _turn_is_running(self.database, turn_id):
                message = str(error).strip() or type(error).__name__
                self.database.fail_turn(turn_id, message, partial_text="".join(partial_text))
                await self._notify(turn_id)

    async def _commit_completion(
        self,
        turn_id: str,
        event: RunnerEvent,
        *,
        emitted_warnings: set[str],
        research_date: date,
    ) -> None:
        raw_answer = event.payload.get("answer")
        if not isinstance(raw_answer, Mapping):
            raise ValueError("Codex completion has no structured answer")
        answer = StructuredAnswer.model_validate(raw_answer)
        raw_session = event.payload.get("session_id")
        if raw_session is not None and not isinstance(raw_session, str):
            raise ValueError("Codex completion has an invalid session ID")
        session_id = raw_session
        citations = await asyncio.to_thread(
            self._enrich_citations,
            answer.citations,
        )
        for warning in answer.warnings:
            if warning not in emitted_warnings:
                emitted_warnings.add(warning)
                await self._append(turn_id, "warning", {"message": warning})
        for citation in citations:
            await self._append(turn_id, "citation", citation.model_dump(mode="json"))
        structured_payload = answer.model_dump(mode="json")
        structured_payload["research_date"] = research_date.isoformat()
        structured_payload["citations"] = [
            citation.model_dump(mode="json") for citation in citations
        ]
        self.database.complete_turn(
            turn_id,
            answer.answer_markdown,
            citations,
            codex_session_id=session_id,
            structured_payload=structured_payload,
        )
        await self._notify(turn_id)

    def _enrich_citations(
        self,
        citations: list[AnswerCitation],
    ) -> list[EnrichedCitation]:
        return [self._enrich_citation(citation) for citation in citations]

    def _enrich_citation(self, citation: AnswerCitation) -> EnrichedCitation:
        record = self.retrieval.repository.get_chunk(citation.chunk_id)
        if record is None:
            raise ValueError(f"citation refers to unknown chunk {citation.chunk_id!r}")
        alignment = self.retrieval.repository.alignment_for(record.chunk_id)
        source_pdf = alignment.source_pdf if alignment is not None else record.source_pdf
        if not source_pdf:
            raise ValueError(f"citation {citation.chunk_id!r} has no source PDF")
        location = (
            self.citation_locator.locate(record, alignment, citation.quote)
            if self.citation_locator is not None
            else None
        )
        pdf_page_start = (
            location.page_number
            if location is not None
            else alignment.pdf_page_start if alignment is not None else None
        )
        pdf_page_end = (
            location.page_number
            if location is not None
            else alignment.pdf_page_end if alignment is not None else None
        )
        return EnrichedCitation(
            **citation.model_dump(),
            title=record.title,
            title_id=record.title_id,
            register_id=record.register_id,
            compilation_number=record.compilation_number,
            effective_from=record.effective_from,
            effective_to=record.effective_to,
            source_id=source_id_for(record.register_id, record.volume),
            source_pdf=source_pdf,
            pdf_page_start=pdf_page_start,
            pdf_page_end=pdf_page_end,
            highlight_quote=citation.quote,
        )

    async def _append(self, turn_id: str, event_type: str, payload: Mapping[str, object]) -> None:
        self.database.append_turn_event(turn_id, event_type, payload)
        await self._notify(turn_id)

    async def _notify(self, turn_id: str) -> None:
        condition = self._conditions.setdefault(turn_id, asyncio.Condition())
        async with condition:
            condition.notify_all()

    async def _cancel_if_disconnected(self, turn_id: str) -> None:
        runtime = self._active.get(turn_id)
        if runtime is None or runtime.subscribers or runtime.task.done():
            return
        try:
            await self.cancel(turn_id)
        except (NotFoundError, ConflictError):
            return

    def _task_done(self, turn_id: str, task: asyncio.Task[None]) -> None:
        runtime = self._active.pop(turn_id, None)
        if runtime is not None and runtime.disconnect_timer is not None:
            runtime.disconnect_timer.cancel()
        if not task.cancelled():
            task.exception()


def create_app(
    settings: Settings,
    database: Database | None = None,
    retrieval: RetrievalService | None = None,
    runner: CodexRunner | None = None,
    today: Callable[[], date] = date.today,
) -> FastAPI:
    """Construct the complete API with injectable runtime dependencies."""

    owns_database = database is None
    active_database = database or Database(settings.database_path)
    active_database.migrate()
    owns_retrieval = retrieval is None
    if retrieval is None:
        repository = CorpusRepository.load(settings.normalized_path, settings.alignment_path)
        retrieval = RetrievalService(
            repository,
            QdrantHybridStore(settings),
            context_limit=settings.context_limit,
        )
    sources = {source.source_id: source for source in retrieval.repository.list_sources()}
    active_runner = runner or CodexRunner(settings)
    supervisor = TurnSupervisor(
        active_database,
        retrieval,
        active_runner,
        citation_locator=PdfQuoteLocator(settings.root),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        owner = _index_owner_context(retrieval)
        with owner:
            active_database.recover_running_turns()
            try:
                yield
            finally:
                await supervisor.shutdown()
                if owns_retrieval:
                    close = getattr(retrieval.store, "close", None)
                    if callable(close):
                        close()
                if owns_database:
                    active_database.close()

    app = FastAPI(
        title="Australian Customs RAG",
        version="1",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.database = active_database
    app.state.retrieval = retrieval
    app.state.runner = active_runner
    app.state.turn_supervisor = supervisor
    app.state.sources = sources
    _register_exception_handlers(app)
    _register_routes(
        app,
        settings,
        active_database,
        retrieval,
        supervisor,
        sources,
        today,
    )
    _mount_frontend(app, settings.frontend_dist_path)
    return app


def warn_if_untrusted_bind(host: str) -> None:
    """Warn when the unauthenticated v1 service is bound beyond loopback."""

    normalized = host.strip().strip("[]").casefold()
    trusted = normalized == "localhost"
    if not trusted:
        try:
            trusted = ipaddress.ip_address(normalized).is_loopback
        except ValueError:
            trusted = False
    if not trusted:
        warnings.warn(
            "Australian Customs RAG v1 has no authentication; expose it only "
            "on a trusted network or behind an authenticated reverse proxy.",
            UserWarning,
            stacklevel=2,
        )


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_problem(_request: Request, error: RequestValidationError) -> JSONResponse:
        detail = "; ".join(
            f"{'.'.join(str(item) for item in issue['loc'])}: {issue['msg']}"
            for issue in error.errors()
        )
        return _problem(422, "Validation Error", detail)

    @app.exception_handler(NotFoundError)
    async def not_found_problem(_request: Request, error: NotFoundError) -> JSONResponse:
        return _problem(404, "Not Found", str(error))

    @app.exception_handler(ConflictError)
    async def conflict_problem(_request: Request, error: ConflictError) -> JSONResponse:
        return _problem(409, "Conflict", str(error))

    @app.exception_handler(ValueError)
    async def value_problem(_request: Request, error: ValueError) -> JSONResponse:
        return _problem(400, "Bad Request", str(error))

    @app.exception_handler(DatabaseError)
    async def database_problem(_request: Request, error: DatabaseError) -> JSONResponse:
        return _problem(500, "Persistence Error", str(error))

    @app.exception_handler(StarletteHTTPException)
    async def http_problem(_request: Request, error: StarletteHTTPException) -> JSONResponse:
        return _problem(error.status_code, _status_title(error.status_code), str(error.detail))


def _register_routes(
    app: FastAPI,
    settings: Settings,
    database: Database,
    retrieval: RetrievalService,
    supervisor: TurnSupervisor,
    sources: Mapping[str, SourceVersion],
    today: Callable[[], date],
) -> None:
    @app.get("/api/health")
    async def health() -> JSONResponse:
        source_paths = [_safe_source_pdf(settings, source) for source in sources.values()]
        checks = {
            "database": database.schema_version == LATEST_DATABASE_SCHEMA_VERSION,
            "manifest": settings.manifest_path.is_file(),
            "normalized_corpus": settings.normalized_path.is_file(),
            "pdf_alignment": settings.alignment_path.is_file(),
            "index_metadata": settings.index_metadata_path.is_file(),
            "source_pdfs": bool(source_paths)
            and all(path is not None and path.is_file() for path in source_paths),
            "frontend": (settings.frontend_dist_path / "index.html").is_file(),
        }
        healthy = all(checks.values())
        return JSONResponse(
            {"status": "ok" if healthy else "degraded", "checks": checks},
            status_code=200 if healthy else 503,
        )

    @app.get("/api/conversations")
    async def list_conversations() -> list[dict[str, object]]:
        return [_conversation_payload(item) for item in database.list_conversations()]

    @app.post("/api/conversations", status_code=201)
    async def create_conversation(body: _ConversationBody) -> dict[str, object]:
        return _conversation_payload(database.create_conversation(body.title))

    @app.get("/api/conversations/{conversation_id}")
    async def get_conversation(conversation_id: str) -> dict[str, object]:
        return _conversation_payload(database.get_conversation(conversation_id))

    @app.patch("/api/conversations/{conversation_id}")
    async def rename_conversation(
        conversation_id: str, body: _ConversationBody
    ) -> dict[str, object]:
        return _conversation_payload(database.rename_conversation(conversation_id, body.title))

    @app.delete("/api/conversations/{conversation_id}", status_code=204)
    async def delete_conversation(conversation_id: str) -> Response:
        conversation = database.get_conversation(conversation_id)
        if conversation.status == "running" and conversation.last_turn_id is not None:
            await supervisor.cancel(conversation.last_turn_id)
        database.delete_conversation(conversation_id)
        return Response(status_code=204)

    @app.get("/api/conversations/{conversation_id}/messages")
    async def list_messages(conversation_id: str) -> list[dict[str, object]]:
        database.get_conversation(conversation_id)
        return [_message_payload(item) for item in database.list_messages(conversation_id)]

    @app.get("/api/conversations/{conversation_id}/document-state")
    async def get_document_state(conversation_id: str) -> dict[str, object]:
        database.get_conversation(conversation_id)
        state = database.get_document_state(conversation_id)
        if state is None:
            raise NotFoundError(f"document state not found for conversation: {conversation_id}")
        return _document_state_payload(state)

    @app.put("/api/conversations/{conversation_id}/document-state")
    async def save_document_state(
        conversation_id: str, body: _DocumentStateBody
    ) -> dict[str, object]:
        if body.source_id not in sources:
            raise NotFoundError(f"source not found: {body.source_id}")
        return _document_state_payload(
            database.save_document_state(
                conversation_id,
                body.source_id,
                body.page,
                body.zoom,
                body.split_ratio,
            )
        )

    @app.post("/api/conversations/{conversation_id}/turns", status_code=202)
    async def create_turn(conversation_id: str, body: _TurnBody) -> dict[str, object]:
        turn = database.start_turn(conversation_id, body.question, today())
        supervisor.start(turn.id, body.question)
        return _turn_payload(turn)

    @app.get("/api/turns/{turn_id}/events")
    async def turn_events(
        turn_id: str,
        last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    ) -> StreamingResponse:
        after = _last_event_number(last_event_id)
        database.get_turn(turn_id)
        return StreamingResponse(
            supervisor.stream_events(turn_id, after=after),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @app.delete("/api/turns/{turn_id}", status_code=204)
    async def cancel_turn(turn_id: str) -> Response:
        await supervisor.cancel(turn_id)
        return Response(status_code=204)

    @app.get("/api/sources")
    async def list_sources() -> list[dict[str, object]]:
        return [
            cast(dict[str, object], source.model_dump(mode="json"))
            for source in sorted(sources.values(), key=lambda item: item.source_id)
        ]

    @app.get("/api/chunks/{chunk_id}")
    async def get_chunk(chunk_id: str) -> dict[str, object]:
        record = retrieval.repository.get_chunk(chunk_id)
        if record is None:
            raise NotFoundError(f"chunk not found: {chunk_id}")
        alignment = retrieval.repository.alignment_for(chunk_id)
        return {
            "record": record.model_dump(mode="json"),
            "alignment": alignment.model_dump(mode="json") if alignment else None,
        }

    @app.get("/api/pdfs/{source_id}")
    async def get_pdf(
        source_id: str,
        range_header: Annotated[str | None, Header(alias="Range")] = None,
    ) -> Response:
        source = sources.get(source_id)
        if source is None:
            raise NotFoundError(f"source not found: {source_id}")
        path = _safe_source_pdf(settings, source)
        if path is None or not path.is_file():
            raise NotFoundError(f"authorised PDF not found for source: {source_id}")
        size = path.stat().st_size
        headers = {"Accept-Ranges": "bytes"}
        if range_header is None:
            return FileResponse(
                path,
                media_type="application/pdf",
                filename=path.name,
                headers=headers,
            )
        byte_range = _parse_range(range_header, size)
        if byte_range is None:
            return _problem(
                416,
                "Range Not Satisfiable",
                "Only one satisfiable byte range is supported",
                headers={"Content-Range": f"bytes */{size}", **headers},
            )
        start, end = byte_range
        with path.open("rb") as stream:
            stream.seek(start)
            content = stream.read(end - start + 1)
        return Response(
            content,
            status_code=206,
            media_type="application/pdf",
            headers={
                **headers,
                "Content-Range": f"bytes {start}-{end}/{size}",
                "Content-Length": str(len(content)),
            },
        )


def _mount_frontend(app: FastAPI, frontend: Path) -> None:
    assets = frontend / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa_fallback(path: str) -> Response:
        if path == "api" or path.startswith("api/"):
            return _problem(404, "Not Found", f"API route not found: /{path}")
        route_root = path.partition("/")[0]
        if path and route_root not in _SPA_ROUTE_ROOTS:
            return _problem(404, "Not Found", f"Route not found: /{path}")
        index = frontend / "index.html"
        if not index.is_file():
            return _problem(
                503,
                "Frontend Unavailable",
                "Compiled frontend is missing; rebuild frontend/dist",
            )
        return FileResponse(index, media_type="text/html")


def _problem(
    status: int,
    title: str,
    detail: str,
    *,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        {
            "type": "about:blank",
            "title": title,
            "status": status,
            "detail": detail,
        },
        status_code=status,
        media_type="application/problem+json",
        headers=dict(headers or {}),
    )


def _status_title(status: int) -> str:
    return {
        400: "Bad Request",
        404: "Not Found",
        405: "Method Not Allowed",
        409: "Conflict",
        416: "Range Not Satisfiable",
        422: "Validation Error",
    }.get(status, "HTTP Error")


def _conversation_payload(row: ConversationRow) -> dict[str, object]:
    return {
        "id": row.id,
        "title": row.title,
        "codex_session_id": row.codex_session_id,
        "status": row.status,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
        "last_turn_id": row.last_turn_id,
        "last_as_of": row.last_as_of.isoformat() if row.last_as_of is not None else None,
    }


def _message_payload(row: MessageRow) -> dict[str, object]:
    return {
        "id": row.id,
        "conversation_id": row.conversation_id,
        "turn_id": row.turn_id,
        "role": row.role,
        "content": row.content,
        "structured_payload": row.structured_payload,
        "failed": row.failed,
        "created_at": row.created_at.isoformat(),
        "citations": [item.model_dump(mode="json") for item in row.citations],
    }


def _turn_payload(row: TurnRow) -> dict[str, object]:
    return {
        "id": row.id,
        "conversation_id": row.conversation_id,
        "state": row.state,
        "child_pid": row.child_pid,
        "error": row.error,
        "as_of": row.as_of.isoformat() if row.as_of is not None else None,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _document_state_payload(row: DocumentStateRow) -> dict[str, object]:
    return {
        "conversation_id": row.conversation_id,
        "source_id": row.source_id,
        "page": row.page,
        "zoom": row.zoom,
        "split_ratio": row.split_ratio,
        "updated_at": row.updated_at.isoformat(),
    }


def _hit_summary(hit: SearchHit) -> dict[str, object]:
    return {
        "chunk_id": hit.record.chunk_id,
        "title": hit.record.title,
        "title_id": hit.record.title_id,
        "provision": hit.record.provision,
        "heading": hit.record.heading,
        "score": hit.score,
        "pdf_page_start": (hit.alignment.pdf_page_start if hit.alignment is not None else None),
    }


def _sse_event(event: TurnEventRow) -> str:
    data = json.dumps(event.payload, separators=(",", ":"), ensure_ascii=False)
    return f"id: {event.event_number}\nevent: {event.event_type}\ndata: {data}\n\n"


def _last_event_number(raw: str | None) -> int:
    if raw is None or not raw.strip():
        return 0
    try:
        value = int(raw)
    except ValueError as error:
        raise ValueError("Last-Event-ID must be a non-negative integer") from error
    if value < 0:
        raise ValueError("Last-Event-ID must be a non-negative integer")
    return value


def _parse_range(raw: str, size: int) -> tuple[int, int] | None:
    if size <= 0 or not raw.startswith("bytes=") or "," in raw:
        return None
    specification = raw[6:].strip()
    if specification.count("-") != 1:
        return None
    start_text, end_text = specification.split("-", 1)
    try:
        if not start_text:
            suffix = int(end_text)
            if suffix <= 0:
                return None
            start = max(0, size - suffix)
            return start, size - 1
        start = int(start_text)
        if start < 0 or start >= size:
            return None
        end = int(end_text) if end_text else size - 1
        if end < start:
            return None
        return start, min(end, size - 1)
    except ValueError:
        return None


def _safe_source_pdf(settings: Settings, source: SourceVersion) -> Path | None:
    root = settings.root.resolve()
    candidate = (root / source.source_pdf).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def _turn_is_running(database: Database, turn_id: str) -> bool:
    try:
        return database.get_turn(turn_id).state == "running"
    except NotFoundError:
        return False


def _call_later(delay: float, callback: Callable[[], None]) -> _CancelHandle:
    return asyncio.get_running_loop().call_later(delay, callback)


def _index_owner_context(
    retrieval: RetrievalService,
) -> AbstractContextManager[None]:
    claim = getattr(retrieval.store, "claim_owner", None)
    if not callable(claim):
        return nullcontext()
    return cast(AbstractContextManager[None], claim("server"))


_SPA_ROUTE_ROOTS = frozenset({"chat", "conversation", "conversations", "research"})
