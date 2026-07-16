from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from math import inf, nan
from pathlib import Path

import pytest

from customs_rag.database import (
    LATEST_DATABASE_SCHEMA_VERSION,
    ConflictError,
    Database,
    DatabaseError,
    NotFoundError,
)
from customs_rag.models import EnrichedCitation


def citation(chunk_id: str = "C1901A00006:71aaai:v1:c1") -> EnrichedCitation:
    return EnrichedCitation(
        chunk_id=chunk_id,
        label="Customs Act 1901 s 71AAAI",
        quote="The Comptroller-General may grant an authority to deal.",
        note="Direct authority provision.",
        title="Customs Act 1901",
        title_id="C1901A00006",
        register_id="C2026C00161",
        compilation_number="191",
        effective_from=date(2026, 3, 28),
        source_id="c2026c00161-v1",
        source_pdf="corpus/raw/customs-act-1901/volume-1.pdf",
        pdf_page_start=212,
        pdf_page_end=212,
        highlight_quote="may grant an authority to deal",
    )


@pytest.fixture
def database(tmp_path: Path):
    instance = Database(tmp_path / "app.db")
    instance.migrate()
    try:
        yield instance
    finally:
        instance.close()


def create_v1_database(path: Path) -> tuple[str, str]:
    conversation_id = "legacy-conversation"
    turn_id = "legacy-turn"
    timestamp = "2026-06-30T00:00:00+00:00"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        );
        CREATE TABLE conversations (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL CHECK(length(trim(title)) > 0),
            codex_session_id TEXT,
            status TEXT NOT NULL DEFAULT 'idle'
                CHECK(status IN ('idle', 'running', 'failed')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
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
        );
        CREATE UNIQUE INDEX one_running_turn_per_conversation
        ON turns(conversation_id) WHERE state = 'running';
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
        );
        """
    )
    connection.execute(
        "INSERT INTO schema_migrations(version, applied_at) VALUES(1, ?)",
        (timestamp,),
    )
    connection.execute(
        """
        INSERT INTO conversations(id, title, status, created_at, updated_at)
        VALUES(?, 'Legacy', 'idle', ?, ?)
        """,
        (conversation_id, timestamp, timestamp),
    )
    connection.execute(
        """
        INSERT INTO turns(id, conversation_id, state, created_at, updated_at)
        VALUES(?, ?, 'completed', ?, ?)
        """,
        (turn_id, conversation_id, timestamp, timestamp),
    )
    connection.commit()
    connection.close()
    return conversation_id, turn_id


def test_migration_is_idempotent_and_enables_wal_and_foreign_keys(
    database: Database,
) -> None:
    database.migrate()

    assert database.schema_version == LATEST_DATABASE_SCHEMA_VERSION == 2
    assert database.pragma("foreign_keys") == 1
    assert str(database.pragma("journal_mode")).casefold() == "wal"


def test_concurrent_migrations_serialize_version_check_and_schema(tmp_path: Path) -> None:
    barrier = threading.Barrier(2)

    class CoordinatedDatabase(Database):
        coordinated = False

        @contextmanager
        def _transaction(self, *, immediate: bool = False) -> Iterator[None]:
            if immediate and not self.coordinated:
                self.coordinated = True
                barrier.wait(timeout=5)
            with super()._transaction(immediate=immediate):
                yield

    path = tmp_path / "concurrent.db"
    bootstrap = sqlite3.connect(path)
    bootstrap.execute("PRAGMA journal_mode = WAL")
    bootstrap.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    bootstrap.close()
    databases = [CoordinatedDatabase(path), CoordinatedDatabase(path)]
    errors: list[BaseException] = []

    def migrate(instance: Database) -> None:
        try:
            instance.migrate()
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=migrate, args=(instance,)) for instance in databases]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    versions = [instance.schema_version for instance in databases]
    for instance in databases:
        instance.close()

    assert errors == []
    assert versions == [2, 2]


def test_v1_database_migrates_legacy_turn_to_nullable_research_date(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy.db"
    conversation_id, turn_id = create_v1_database(path)

    first = Database(path)
    first.migrate()

    assert first.schema_version == LATEST_DATABASE_SCHEMA_VERSION == 2
    assert first.get_turn(turn_id).as_of is None
    assert first.get_conversation(conversation_id).last_as_of is None

    turn = first.start_turn(conversation_id, "What rate applies?", date(2026, 7, 1))
    first.close()

    second = Database(path)
    second.migrate()

    assert second.get_turn(turn.id).as_of == date(2026, 7, 1)
    assert second.get_conversation(conversation_id).last_turn_id == turn.id
    assert second.get_conversation(conversation_id).last_as_of == date(2026, 7, 1)
    second.close()


def test_migration_rejects_a_newer_database_schema(tmp_path: Path) -> None:
    path = tmp_path / "future.db"
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    connection.execute(
        "INSERT INTO schema_migrations(version, applied_at) VALUES(3, ?)",
        ("2026-07-01T00:00:00+00:00",),
    )
    connection.commit()
    connection.close()

    database = Database(path)
    with pytest.raises(DatabaseError, match="schema 3 is newer than supported"):
        database.migrate()
    database.close()


def test_start_turn_requires_a_non_null_research_date(database: Database) -> None:
    missing_date = database.create_conversation("Missing date")
    null_date = database.create_conversation("Null date")

    with pytest.raises(TypeError):
        database.start_turn(missing_date.id, "Question")  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="as_of"):
        database.start_turn(null_date.id, "Question", None)  # type: ignore[arg-type]


def test_commit_failure_rolls_back_and_leaves_connection_usable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_connect = sqlite3.connect

    class FailingCommitConnection(sqlite3.Connection):
        fail_commit = False
        rollback_count = 0

        def commit(self) -> None:
            if self.fail_commit:
                self.fail_commit = False
                raise sqlite3.OperationalError("simulated disk failure")
            super().commit()

        def rollback(self) -> None:
            self.rollback_count += 1
            super().rollback()

    def connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        kwargs["factory"] = FailingCommitConnection
        return real_connect(*args, **kwargs)

    monkeypatch.setattr("customs_rag.database.sqlite3.connect", connect)
    database = Database(tmp_path / "commit.db")
    database.migrate()
    connection = database._connection
    assert isinstance(connection, FailingCommitConnection)
    connection.fail_commit = True

    with pytest.raises(sqlite3.OperationalError, match="simulated disk failure"):
        database.create_conversation("Rolled back")

    assert not connection.in_transaction
    assert connection.rollback_count >= 1
    assert database.list_conversations() == []
    assert database.create_conversation("Still usable").title == "Still usable"
    database.close()


def test_conversation_and_view_state_survive_restart(tmp_path: Path) -> None:
    path = tmp_path / "app.db"
    first = Database(path)
    first.migrate()
    conversation = first.create_conversation("Import valuation")
    first.set_codex_session(conversation.id, "018f-session")
    first.save_document_state(conversation.id, "c2026c00161-v3", 412, 1.25, 0.43)
    first.close()

    second = Database(path)
    second.migrate()
    loaded = second.get_conversation(conversation.id)
    state = second.get_document_state(conversation.id)
    second.close()

    assert loaded.codex_session_id == "018f-session"
    assert state is not None
    assert state.page == 412
    assert state.zoom == 1.25
    assert state.split_ratio == 0.43


def test_conversations_list_rename_and_missing_errors(database: Database) -> None:
    first = database.create_conversation("Valuation")
    second = database.create_conversation("Warehousing")

    renamed = database.rename_conversation(first.id, "Import valuation")

    assert renamed.title == "Import valuation"
    assert {item.id for item in database.list_conversations()} == {
        first.id,
        second.id,
    }
    with pytest.raises(NotFoundError, match="conversation"):
        database.get_conversation("missing")
    with pytest.raises(ValueError, match="title"):
        database.rename_conversation(first.id, "   ")


def test_only_one_turn_can_run_per_conversation(database: Database) -> None:
    conversation = database.create_conversation("Authority")
    turn = database.start_turn(conversation.id, "What is the authority?", date(2026, 7, 1))

    with pytest.raises(ConflictError, match="active turn"):
        database.start_turn(conversation.id, "A second question", date(2026, 7, 1))

    assert database.get_turn(turn.id).state == "running"
    assert [message.content for message in database.list_messages(conversation.id)] == [
        "What is the authority?"
    ]


def test_turn_events_are_monotonic_and_support_replay(database: Database) -> None:
    conversation = database.create_conversation("Events")
    turn = database.start_turn(conversation.id, "Question", date(2026, 7, 1))

    first = database.append_turn_event(turn.id, "status", {"message": "Searching"})
    second = database.append_turn_event(turn.id, "delta", {"text": "The Act"})
    third = database.append_turn_event(turn.id, "warning", {"text": "Currency"})

    assert [first.event_number, second.event_number, third.event_number] == [1, 2, 3]
    assert [event.event_number for event in database.list_turn_events(turn.id, after=1)] == [
        2,
        3,
    ]
    assert database.list_turn_events(turn.id, after=3) == []


def test_event_payload_rejects_non_finite_json_numbers(database: Database) -> None:
    conversation = database.create_conversation("Strict JSON")
    turn = database.start_turn(conversation.id, "Question", date(2026, 7, 1))

    with pytest.raises(ValueError, match="JSON serializable"):
        database.append_turn_event(turn.id, "status", {"progress": nan})

    assert database.list_turn_events(turn.id, after=0) == []


def test_complete_turn_atomically_persists_answer_citations_session_and_event(
    database: Database,
) -> None:
    conversation = database.create_conversation("Authority")
    turn = database.start_turn(
        conversation.id, "What does section 71AAAI do?", date(2026, 7, 1)
    )
    database.append_turn_event(turn.id, "status", {"message": "Researching"})
    citations = [citation(), citation("C1901A00006:71aaa:v1:c1")]

    answer = database.complete_turn(
        turn.id,
        "Section 71AAAI permits an authority to deal.",
        citations,
        codex_session_id="0190-thread",
        structured_payload={"warnings": [], "cannot_answer": False},
    )

    messages = database.list_messages(conversation.id)
    assert answer.role == "assistant"
    assert [message.role for message in messages] == ["user", "assistant"]
    assert list(messages[1].citations) == citations
    assert messages[1].structured_payload == {
        "warnings": [],
        "cannot_answer": False,
    }
    assert database.get_turn(turn.id).state == "completed"
    assert database.get_conversation(conversation.id).codex_session_id == "0190-thread"
    assert [event.event_type for event in database.list_turn_events(turn.id, after=0)] == [
        "status",
        "complete",
    ]


def test_invalid_citation_rolls_back_completion(database: Database) -> None:
    conversation = database.create_conversation("Rollback")
    turn = database.start_turn(conversation.id, "Question", date(2026, 7, 1))
    invalid = {
        **citation().model_dump(mode="json"),
        "source_id": "",
    }

    with pytest.raises(ValueError):
        database.complete_turn(turn.id, "Uncommitted answer", [invalid])

    assert database.get_turn(turn.id).state == "running"
    assert [message.role for message in database.list_messages(conversation.id)] == ["user"]
    assert database.list_turn_events(turn.id, after=0) == []


def test_failed_turn_persists_partial_failed_message(database: Database) -> None:
    conversation = database.create_conversation("Failure")
    turn = database.start_turn(conversation.id, "Question", date(2026, 7, 1))

    message = database.fail_turn(
        turn.id,
        "Codex exited with status 1",
        partial_text="A partial response",
    )

    assert message.failed
    assert message.content == "A partial response"
    assert database.get_turn(turn.id).state == "failed"
    assert database.get_turn(turn.id).error == "Codex exited with status 1"
    assert database.get_conversation(conversation.id).status == "failed"
    assert database.list_turn_events(turn.id, after=0)[-1].event_type == "error"


def test_cancel_turn_releases_active_turn_constraint(database: Database) -> None:
    conversation = database.create_conversation("Cancel")
    first = database.start_turn(conversation.id, "Question", date(2026, 7, 1))

    database.cancel_turn(first.id)
    second = database.start_turn(conversation.id, "Try again", date(2026, 7, 2))

    assert database.get_turn(first.id).state == "cancelled"
    assert database.get_turn(second.id).state == "running"
    assert database.list_turn_events(first.id, after=0)[-1].event_type == "cancelled"


def test_restart_recovery_fails_orphaned_turn_and_allows_retry(tmp_path: Path) -> None:
    path = tmp_path / "restart.db"
    first = Database(path)
    first.migrate()
    conversation = first.create_conversation("Restart")
    orphan = first.start_turn(
        conversation.id, "Interrupted question", date(2026, 7, 1)
    )
    first.close()

    second = Database(path)
    second.migrate()
    recovered = second.recover_running_turns("server restarted")
    retry = second.start_turn(conversation.id, "Retry", date(2026, 7, 2))

    assert recovered == 1
    assert second.get_turn(orphan.id).state == "failed"
    assert second.get_turn(orphan.id).error == "server restarted"
    assert second.list_turn_events(orphan.id, after=0)[-1].event_type == "error"
    assert retry.state == "running"
    second.close()


def test_delete_conversation_cascades_messages_turns_events_and_state(
    database: Database,
) -> None:
    conversation = database.create_conversation("Delete")
    turn = database.start_turn(conversation.id, "Question", date(2026, 7, 1))
    database.append_turn_event(turn.id, "status", {"message": "Working"})
    database.save_document_state(conversation.id, "c2026c00161-v1", 3, 1.0, 0.43)

    database.delete_conversation(conversation.id)

    assert database.list_messages(conversation.id) == []
    assert database.list_turn_events(turn.id, after=0) == []
    assert database.get_document_state(conversation.id) is None
    with pytest.raises(NotFoundError):
        database.get_turn(turn.id)


@pytest.mark.parametrize(
    ("page", "zoom", "split_ratio"),
    [
        (0, 1.0, 0.43),
        (1, 0.0, 0.43),
        (1, inf, 0.43),
        (1, nan, 0.43),
        (1, 1.0, 1.1),
    ],
)
def test_document_state_validates_ranges(
    database: Database, page: int, zoom: float, split_ratio: float
) -> None:
    conversation = database.create_conversation("State")

    with pytest.raises(ValueError):
        database.save_document_state(conversation.id, "c2026c00161-v1", page, zoom, split_ratio)
