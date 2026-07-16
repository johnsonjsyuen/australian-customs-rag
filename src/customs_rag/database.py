"""Transactional SQLite persistence for conversations and streamed turns."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from math import isfinite
from pathlib import Path
from typing import Literal, cast
from uuid import uuid4

from pydantic import ValidationError

from customs_rag.models import EnrichedCitation

ConversationStatus = Literal["idle", "running", "failed"]
MessageRole = Literal["user", "assistant"]
TurnState = Literal["running", "completed", "failed", "cancelled"]
CitationInput = EnrichedCitation | Mapping[str, object]
LATEST_DATABASE_SCHEMA_VERSION = 2


class DatabaseError(RuntimeError):
    """Base class for persistence errors that callers can present safely."""


class NotFoundError(DatabaseError):
    """Raised when a requested persisted object does not exist."""


class ConflictError(DatabaseError):
    """Raised when a state transition violates a concurrency invariant."""


@dataclass(frozen=True)
class ConversationRow:
    id: str
    title: str
    codex_session_id: str | None
    status: ConversationStatus
    created_at: datetime
    updated_at: datetime
    last_turn_id: str | None
    last_as_of: date | None


@dataclass(frozen=True)
class MessageRow:
    id: str
    conversation_id: str
    turn_id: str | None
    role: MessageRole
    content: str
    structured_payload: dict[str, object] | None
    failed: bool
    created_at: datetime
    citations: tuple[EnrichedCitation, ...]


@dataclass(frozen=True)
class TurnRow:
    id: str
    conversation_id: str
    state: TurnState
    child_pid: int | None
    error: str | None
    as_of: date | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class TurnEventRow:
    turn_id: str
    event_number: int
    event_type: str
    payload: dict[str, object]
    created_at: datetime


@dataclass(frozen=True)
class DocumentStateRow:
    conversation_id: str
    source_id: str
    page: int
    zoom: float
    split_ratio: float
    updated_at: datetime


class Database:
    """Small explicit repository over one SQLite connection."""

    def __init__(self, path: Path) -> None:
        self.path = path
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.RLock()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def migrate(self) -> None:
        """Apply ordered schema migrations transactionally and enable safety pragmas."""

        with self._lock:
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._connection.execute("PRAGMA journal_mode = WAL")
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )

        v1_statements = (
            """
            CREATE TABLE conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL CHECK(length(trim(title)) > 0),
                codex_session_id TEXT,
                status TEXT NOT NULL DEFAULT 'idle'
                    CHECK(status IN ('idle', 'running', 'failed')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE turns (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL
                    REFERENCES conversations(id) ON DELETE CASCADE,
                state TEXT NOT NULL
                    CHECK(state IN ('running', 'completed', 'failed', 'cancelled')),
                child_pid INTEGER CHECK(child_pid IS NULL OR child_pid > 0),
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE UNIQUE INDEX one_running_turn_per_conversation
            ON turns(conversation_id) WHERE state = 'running'
            """,
            """
            CREATE TABLE messages (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL
                    REFERENCES conversations(id) ON DELETE CASCADE,
                turn_id TEXT REFERENCES turns(id) ON DELETE CASCADE,
                role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                structured_payload TEXT,
                failed INTEGER NOT NULL DEFAULT 0 CHECK(failed IN (0, 1)),
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE citations (
                id TEXT PRIMARY KEY,
                message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                ordinal INTEGER NOT NULL CHECK(ordinal >= 0),
                payload TEXT NOT NULL,
                UNIQUE(message_id, ordinal)
            )
            """,
            """
            CREATE TABLE turn_events (
                id TEXT PRIMARY KEY,
                turn_id TEXT NOT NULL REFERENCES turns(id) ON DELETE CASCADE,
                event_number INTEGER NOT NULL CHECK(event_number >= 1),
                event_type TEXT NOT NULL CHECK(length(trim(event_type)) > 0),
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(turn_id, event_number)
            )
            """,
            """
            CREATE TABLE document_state (
                conversation_id TEXT PRIMARY KEY
                    REFERENCES conversations(id) ON DELETE CASCADE,
                source_id TEXT NOT NULL CHECK(length(trim(source_id)) > 0),
                page INTEGER NOT NULL CHECK(page >= 1),
                zoom REAL NOT NULL CHECK(zoom > 0),
                split_ratio REAL NOT NULL CHECK(split_ratio > 0 AND split_ratio < 1),
                updated_at TEXT NOT NULL
            )
            """,
        )
        migrations = {
            1: v1_statements,
            2: ("ALTER TABLE turns ADD COLUMN as_of_date TEXT",),
        }
        with self._transaction(immediate=True):
            row = self._connection.execute(
                "SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations"
            ).fetchone()
            current = int(row["version"] if row is not None else 0)
            if current > LATEST_DATABASE_SCHEMA_VERSION:
                raise DatabaseError(f"database schema {current} is newer than supported")
            for version in range(current + 1, LATEST_DATABASE_SCHEMA_VERSION + 1):
                for statement in migrations[version]:
                    self._connection.execute(statement)
                self._connection.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES(?, ?)",
                    (version, _now_text()),
                )

    @property
    def schema_version(self) -> int:
        with self._lock:
            row = self._connection.execute(
                "SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations"
            ).fetchone()
        return int(row["version"] if row is not None else 0)

    def pragma(self, name: str) -> object:
        if name not in {"foreign_keys", "journal_mode"}:
            raise ValueError(f"unsupported pragma: {name}")
        with self._lock:
            row = self._connection.execute(f"PRAGMA {name}").fetchone()
        return row[0] if row is not None else None

    def create_conversation(self, title: str) -> ConversationRow:
        normalized = _nonempty(title, "title")
        conversation_id = str(uuid4())
        now = _now_text()
        with self._transaction():
            self._connection.execute(
                """
                INSERT INTO conversations(id, title, status, created_at, updated_at)
                VALUES(?, ?, 'idle', ?, ?)
                """,
                (conversation_id, normalized, now, now),
            )
        return self.get_conversation(conversation_id)

    def list_conversations(self) -> list[ConversationRow]:
        with self._lock:
            rows = self._connection.execute(
                f"{_CONVERSATION_SELECT} ORDER BY c.updated_at DESC, c.rowid DESC"
            ).fetchall()
        return [_conversation_from_row(row) for row in rows]

    def get_conversation(self, conversation_id: str) -> ConversationRow:
        with self._lock:
            row = self._connection.execute(
                f"{_CONVERSATION_SELECT} WHERE c.id = ?", (conversation_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"conversation not found: {conversation_id}")
        return _conversation_from_row(row)

    def rename_conversation(self, conversation_id: str, title: str) -> ConversationRow:
        normalized = _nonempty(title, "title")
        with self._transaction():
            cursor = self._connection.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (normalized, _now_text(), conversation_id),
            )
            if cursor.rowcount != 1:
                raise NotFoundError(f"conversation not found: {conversation_id}")
        return self.get_conversation(conversation_id)

    def delete_conversation(self, conversation_id: str) -> None:
        with self._transaction():
            cursor = self._connection.execute(
                "DELETE FROM conversations WHERE id = ?", (conversation_id,)
            )
            if cursor.rowcount != 1:
                raise NotFoundError(f"conversation not found: {conversation_id}")

    def set_codex_session(
        self, conversation_id: str, codex_session_id: str | None
    ) -> ConversationRow:
        if codex_session_id is not None:
            codex_session_id = _nonempty(codex_session_id, "Codex session ID")
        with self._transaction():
            cursor = self._connection.execute(
                """
                UPDATE conversations
                SET codex_session_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (codex_session_id, _now_text(), conversation_id),
            )
            if cursor.rowcount != 1:
                raise NotFoundError(f"conversation not found: {conversation_id}")
        return self.get_conversation(conversation_id)

    def start_turn(self, conversation_id: str, question: str, as_of: date) -> TurnRow:
        normalized_question = _nonempty(question, "question")
        if not isinstance(as_of, date) or isinstance(as_of, datetime):
            raise ValueError("as_of must be a date")
        turn_id = str(uuid4())
        now = _now_text()
        try:
            with self._transaction(immediate=True):
                self._require_conversation(conversation_id)
                self._connection.execute(
                    """
                    INSERT INTO turns(
                        id, conversation_id, state, as_of_date, created_at, updated_at
                    ) VALUES(?, ?, 'running', ?, ?, ?)
                    """,
                    (turn_id, conversation_id, as_of.isoformat(), now, now),
                )
                self._connection.execute(
                    """
                    INSERT INTO messages(
                        id, conversation_id, turn_id, role, content, created_at
                    ) VALUES(?, ?, ?, 'user', ?, ?)
                    """,
                    (str(uuid4()), conversation_id, turn_id, normalized_question, now),
                )
                self._connection.execute(
                    """
                    UPDATE conversations
                    SET status = 'running', updated_at = ? WHERE id = ?
                    """,
                    (now, conversation_id),
                )
        except sqlite3.IntegrityError as error:
            if "turns.conversation_id" in str(error):
                raise ConflictError(
                    f"conversation already has an active turn: {conversation_id}"
                ) from error
            raise
        return self.get_turn(turn_id)

    def get_turn(self, turn_id: str) -> TurnRow:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM turns WHERE id = ?", (turn_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"turn not found: {turn_id}")
        return _turn_from_row(row)

    def set_turn_process(self, turn_id: str, child_pid: int | None) -> TurnRow:
        if child_pid is not None and child_pid < 1:
            raise ValueError("child_pid must be positive")
        with self._transaction(immediate=True):
            cursor = self._connection.execute(
                """
                UPDATE turns SET child_pid = ?, updated_at = ?
                WHERE id = ? AND state = 'running'
                """,
                (child_pid, _now_text(), turn_id),
            )
            if cursor.rowcount != 1:
                row = self._connection.execute(
                    "SELECT state FROM turns WHERE id = ?", (turn_id,)
                ).fetchone()
                if row is None:
                    raise NotFoundError(f"turn not found: {turn_id}")
                raise ConflictError(f"turn is not running: {turn_id} ({row['state']})")
        return self.get_turn(turn_id)

    def append_turn_event(
        self, turn_id: str, event_type: str, payload: Mapping[str, object]
    ) -> TurnEventRow:
        normalized_type = _nonempty(event_type, "event type")
        payload_json = _encode_object(payload)
        with self._transaction(immediate=True):
            self._require_running_turn(turn_id)
            event = self._append_event(turn_id, normalized_type, payload_json)
        return event

    def list_turn_events(self, turn_id: str, after: int = 0) -> list[TurnEventRow]:
        if after < 0:
            raise ValueError("after must not be negative")
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM turn_events
                WHERE turn_id = ? AND event_number > ?
                ORDER BY event_number
                """,
                (turn_id, after),
            ).fetchall()
        return [_event_from_row(row) for row in rows]

    def complete_turn(
        self,
        turn_id: str,
        content: str,
        citations: Sequence[CitationInput],
        *,
        codex_session_id: str | None = None,
        structured_payload: Mapping[str, object] | None = None,
    ) -> MessageRow:
        validated_citations = _validate_citations(citations)
        if codex_session_id is not None:
            codex_session_id = _nonempty(codex_session_id, "Codex session ID")
        structured_json = (
            _encode_object(structured_payload) if structured_payload is not None else None
        )
        message_id = str(uuid4())
        now = _now_text()
        with self._transaction(immediate=True):
            turn = self._require_running_turn(turn_id)
            self._connection.execute(
                """
                INSERT INTO messages(
                    id, conversation_id, turn_id, role, content,
                    structured_payload, failed, created_at
                ) VALUES(?, ?, ?, 'assistant', ?, ?, 0, ?)
                """,
                (
                    message_id,
                    turn.conversation_id,
                    turn.id,
                    content,
                    structured_json,
                    now,
                ),
            )
            for ordinal, item in enumerate(validated_citations):
                self._connection.execute(
                    """
                    INSERT INTO citations(id, message_id, ordinal, payload)
                    VALUES(?, ?, ?, ?)
                    """,
                    (str(uuid4()), message_id, ordinal, item.model_dump_json()),
                )
            self._connection.execute(
                """
                UPDATE turns
                SET state = 'completed', child_pid = NULL, error = NULL, updated_at = ?
                WHERE id = ?
                """,
                (now, turn.id),
            )
            self._connection.execute(
                """
                UPDATE conversations
                SET status = 'idle', codex_session_id = COALESCE(?, codex_session_id),
                    updated_at = ?
                WHERE id = ?
                """,
                (codex_session_id, now, turn.conversation_id),
            )
            self._append_event(
                turn.id,
                "complete",
                _encode_object(
                    {
                        "message_id": message_id,
                        "citation_count": len(validated_citations),
                    }
                ),
            )
        return self._get_message(message_id)

    def fail_turn(self, turn_id: str, error: str, *, partial_text: str = "") -> MessageRow:
        normalized_error = _nonempty(error, "error")
        message_id = str(uuid4())
        now = _now_text()
        with self._transaction(immediate=True):
            turn = self._require_running_turn(turn_id)
            self._connection.execute(
                """
                INSERT INTO messages(
                    id, conversation_id, turn_id, role, content,
                    structured_payload, failed, created_at
                ) VALUES(?, ?, ?, 'assistant', ?, ?, 1, ?)
                """,
                (
                    message_id,
                    turn.conversation_id,
                    turn.id,
                    partial_text,
                    _encode_object({"error": normalized_error}),
                    now,
                ),
            )
            self._connection.execute(
                """
                UPDATE turns
                SET state = 'failed', child_pid = NULL, error = ?, updated_at = ?
                WHERE id = ?
                """,
                (normalized_error, now, turn.id),
            )
            self._connection.execute(
                """
                UPDATE conversations SET status = 'failed', updated_at = ? WHERE id = ?
                """,
                (now, turn.conversation_id),
            )
            self._append_event(
                turn.id,
                "error",
                _encode_object({"message": normalized_error, "message_id": message_id}),
            )
        return self._get_message(message_id)

    def cancel_turn(self, turn_id: str) -> TurnRow:
        now = _now_text()
        with self._transaction(immediate=True):
            turn = self._require_running_turn(turn_id)
            self._connection.execute(
                """
                UPDATE turns
                SET state = 'cancelled', child_pid = NULL, updated_at = ?
                WHERE id = ?
                """,
                (now, turn.id),
            )
            self._connection.execute(
                """
                UPDATE conversations SET status = 'idle', updated_at = ? WHERE id = ?
                """,
                (now, turn.conversation_id),
            )
            self._append_event(turn.id, "cancelled", _encode_object({}))
        return self.get_turn(turn_id)

    def recover_running_turns(self, error: str = "server restarted") -> int:
        """Fail turns whose child process could not survive a server restart."""

        normalized_error = _nonempty(error, "error")
        now = _now_text()
        with self._transaction(immediate=True):
            rows = self._connection.execute(
                """
                SELECT id, conversation_id FROM turns
                WHERE state = 'running' ORDER BY created_at, rowid
                """
            ).fetchall()
            for row in rows:
                turn_id = str(row["id"])
                conversation_id = str(row["conversation_id"])
                self._connection.execute(
                    """
                    UPDATE turns
                    SET state = 'failed', child_pid = NULL, error = ?, updated_at = ?
                    WHERE id = ? AND state = 'running'
                    """,
                    (normalized_error, now, turn_id),
                )
                self._connection.execute(
                    """
                    UPDATE conversations
                    SET status = 'failed', updated_at = ? WHERE id = ?
                    """,
                    (now, conversation_id),
                )
                self._append_event(
                    turn_id,
                    "error",
                    _encode_object({"message": normalized_error, "recovered_after_restart": True}),
                )
        return len(rows)

    def list_messages(self, conversation_id: str) -> list[MessageRow]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM messages WHERE conversation_id = ?
                ORDER BY created_at, rowid
                """,
                (conversation_id,),
            ).fetchall()
            return [self._message_from_row(row) for row in rows]

    def save_document_state(
        self,
        conversation_id: str,
        source_id: str,
        page: int,
        zoom: float,
        split_ratio: float,
    ) -> DocumentStateRow:
        normalized_source = _nonempty(source_id, "source ID")
        if page < 1:
            raise ValueError("page must be at least 1")
        if not isfinite(zoom) or zoom <= 0:
            raise ValueError("zoom must be finite and positive")
        if not isfinite(split_ratio) or not 0 < split_ratio < 1:
            raise ValueError("split_ratio must be between 0 and 1")
        now = _now_text()
        with self._transaction():
            self._require_conversation(conversation_id)
            self._connection.execute(
                """
                INSERT INTO document_state(
                    conversation_id, source_id, page, zoom, split_ratio, updated_at
                ) VALUES(?, ?, ?, ?, ?, ?)
                ON CONFLICT(conversation_id) DO UPDATE SET
                    source_id = excluded.source_id,
                    page = excluded.page,
                    zoom = excluded.zoom,
                    split_ratio = excluded.split_ratio,
                    updated_at = excluded.updated_at
                """,
                (conversation_id, normalized_source, page, zoom, split_ratio, now),
            )
        state = self.get_document_state(conversation_id)
        if state is None:  # guarded by the successful upsert
            raise DatabaseError("document state disappeared after save")
        return state

    def get_document_state(self, conversation_id: str) -> DocumentStateRow | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM document_state WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
        return _document_state_from_row(row) if row is not None else None

    @contextmanager
    def _transaction(self, *, immediate: bool = False) -> Iterator[None]:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            try:
                yield
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise

    def _require_conversation(self, conversation_id: str) -> sqlite3.Row:
        row = self._connection.execute(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"conversation not found: {conversation_id}")
        return cast(sqlite3.Row, row)

    def _require_running_turn(self, turn_id: str) -> TurnRow:
        row = self._connection.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"turn not found: {turn_id}")
        turn = _turn_from_row(row)
        if turn.state != "running":
            raise ConflictError(f"turn is not running: {turn_id} ({turn.state})")
        return turn

    def _append_event(self, turn_id: str, event_type: str, payload_json: str) -> TurnEventRow:
        row = self._connection.execute(
            """
            SELECT COALESCE(MAX(event_number), 0) + 1 AS next_number
            FROM turn_events WHERE turn_id = ?
            """,
            (turn_id,),
        ).fetchone()
        event_number = int(row["next_number"] if row is not None else 1)
        now = _now_text()
        self._connection.execute(
            """
            INSERT INTO turn_events(
                id, turn_id, event_number, event_type, payload, created_at
            ) VALUES(?, ?, ?, ?, ?, ?)
            """,
            (str(uuid4()), turn_id, event_number, event_type, payload_json, now),
        )
        return TurnEventRow(
            turn_id=turn_id,
            event_number=event_number,
            event_type=event_type,
            payload=_decode_object(payload_json),
            created_at=_parse_datetime(now),
        )

    def _get_message(self, message_id: str) -> MessageRow:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM messages WHERE id = ?", (message_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"message not found: {message_id}")
            return self._message_from_row(row)

    def _message_from_row(self, row: sqlite3.Row) -> MessageRow:
        citation_rows = self._connection.execute(
            "SELECT payload FROM citations WHERE message_id = ? ORDER BY ordinal",
            (str(row["id"]),),
        ).fetchall()
        citations = tuple(
            EnrichedCitation.model_validate_json(str(item["payload"])) for item in citation_rows
        )
        raw_payload = row["structured_payload"]
        return MessageRow(
            id=str(row["id"]),
            conversation_id=str(row["conversation_id"]),
            turn_id=str(row["turn_id"]) if row["turn_id"] is not None else None,
            role=cast(MessageRole, str(row["role"])),
            content=str(row["content"]),
            structured_payload=(
                _decode_object(str(raw_payload)) if raw_payload is not None else None
            ),
            failed=bool(row["failed"]),
            created_at=_parse_datetime(str(row["created_at"])),
            citations=citations,
        )


_CONVERSATION_SELECT = """
SELECT c.*,
       (SELECT t.id FROM turns AS t
        WHERE t.conversation_id = c.id
        ORDER BY t.created_at DESC, t.rowid DESC LIMIT 1) AS last_turn_id,
       (SELECT t.as_of_date FROM turns AS t
        WHERE t.conversation_id = c.id
        ORDER BY t.created_at DESC, t.rowid DESC LIMIT 1) AS last_as_of
FROM conversations AS c
"""


def _conversation_from_row(row: sqlite3.Row) -> ConversationRow:
    return ConversationRow(
        id=str(row["id"]),
        title=str(row["title"]),
        codex_session_id=(
            str(row["codex_session_id"]) if row["codex_session_id"] is not None else None
        ),
        status=cast(ConversationStatus, str(row["status"])),
        created_at=_parse_datetime(str(row["created_at"])),
        updated_at=_parse_datetime(str(row["updated_at"])),
        last_turn_id=(str(row["last_turn_id"]) if row["last_turn_id"] is not None else None),
        last_as_of=(
            date.fromisoformat(str(row["last_as_of"]))
            if row["last_as_of"] is not None
            else None
        ),
    )


def _turn_from_row(row: sqlite3.Row) -> TurnRow:
    return TurnRow(
        id=str(row["id"]),
        conversation_id=str(row["conversation_id"]),
        state=cast(TurnState, str(row["state"])),
        child_pid=int(row["child_pid"]) if row["child_pid"] is not None else None,
        error=str(row["error"]) if row["error"] is not None else None,
        as_of=(
            date.fromisoformat(str(row["as_of_date"]))
            if row["as_of_date"] is not None
            else None
        ),
        created_at=_parse_datetime(str(row["created_at"])),
        updated_at=_parse_datetime(str(row["updated_at"])),
    )


def _event_from_row(row: sqlite3.Row) -> TurnEventRow:
    return TurnEventRow(
        turn_id=str(row["turn_id"]),
        event_number=int(row["event_number"]),
        event_type=str(row["event_type"]),
        payload=_decode_object(str(row["payload"])),
        created_at=_parse_datetime(str(row["created_at"])),
    )


def _document_state_from_row(row: sqlite3.Row) -> DocumentStateRow:
    return DocumentStateRow(
        conversation_id=str(row["conversation_id"]),
        source_id=str(row["source_id"]),
        page=int(row["page"]),
        zoom=float(row["zoom"]),
        split_ratio=float(row["split_ratio"]),
        updated_at=_parse_datetime(str(row["updated_at"])),
    )


def _validate_citations(citations: Sequence[CitationInput]) -> list[EnrichedCitation]:
    validated: list[EnrichedCitation] = []
    try:
        for item in citations:
            validated.append(
                item
                if isinstance(item, EnrichedCitation)
                else EnrichedCitation.model_validate(item)
            )
    except ValidationError as error:
        raise ValueError(f"invalid citation: {error}") from error
    return validated


def _nonempty(value: str, label: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{label} must not be empty")
    return normalized


def _encode_object(value: Mapping[str, object]) -> str:
    try:
        return json.dumps(
            dict(value), ensure_ascii=False, sort_keys=True, allow_nan=False
        )
    except (TypeError, ValueError) as error:
        raise ValueError(f"value is not JSON serializable: {error}") from error


def _decode_object(value: str) -> dict[str, object]:
    decoded = json.loads(value)
    if not isinstance(decoded, dict):
        raise DatabaseError("stored JSON payload is not an object")
    return cast(dict[str, object], decoded)


def _now_text() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value)
