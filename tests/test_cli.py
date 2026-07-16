from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from click import unstyle
from typer.main import get_command
from typer.testing import CliRunner

import customs_rag.api as api_module
import customs_rag.cli as cli_module
from customs_rag.cli import RetrievalBundle, create_cli, doctor_report
from customs_rag.index import IndexOwnershipError
from customs_rag.models import (
    IndexMetadata,
    IngestionReport,
    PdfAlignment,
    ProvisionRecord,
    SearchHit,
    SearchResponse,
)
from customs_rag.settings import Settings


def make_record(**updates: Any) -> ProvisionRecord:
    values: dict[str, Any] = {
        "title": "Customs Act 1901",
        "title_id": "C1901A00006",
        "register_id": "C2026C00161",
        "compilation_number": "191",
        "compilation_date": date(2026, 3, 28),
        "effective_from": date(2026, 3, 28),
        "volume": 1,
        "source_docx": "corpus/raw/customs-act.docx",
        "source_pdf": "corpus/raw/customs-act.pdf",
        "source_url": "https://www.legislation.gov.au/C2026C00161",
        "instrument_kind": "act",
        "provision": "71AAAI",
        "heading": "Authority to deal",
        "source_text": "The Collector may grant an authority to deal with the goods.",
    }
    values.update(updates)
    return ProvisionRecord.from_text(**values)


def make_alignment(record: ProvisionRecord) -> PdfAlignment:
    assert record.source_pdf is not None
    return PdfAlignment(
        chunk_id=record.chunk_id,
        source_pdf=record.source_pdf,
        pdf_page_start=212,
        pdf_page_end=212,
        highlight_quote="authority to deal",
        alignment_confidence=0.97,
    )


class FakeRepository:
    def __init__(self, records: Sequence[ProvisionRecord]) -> None:
        self.records = list(records)

    def get_chunk(self, chunk_id: str) -> ProvisionRecord | None:
        return next((record for record in self.records if record.chunk_id == chunk_id), None)

    def list_sources(self) -> list[object]:
        from customs_rag.repository import CorpusRepository

        return list(CorpusRepository(self.records, []).list_sources())


class FakeRetrieval:
    def __init__(self, record: ProvisionRecord) -> None:
        self.record = record
        self.alignment = make_alignment(record)
        self.search_calls: list[dict[str, object]] = []

    def search(
        self,
        query: str,
        title_ids: list[str] | None = None,
        as_of: date | None = None,
        top_k: int = 8,
        operative_only: bool = True,
    ) -> SearchResponse:
        self.search_calls.append(
            {
                "query": query,
                "title_ids": title_ids,
                "as_of": as_of,
                "top_k": top_k,
                "operative_only": operative_only,
            }
        )
        return SearchResponse(
            query=query,
            hits=[SearchHit(record=self.record, alignment=self.alignment, score=0.91)],
            warnings=["C98 must be read with C2026A00059"],
        )

    def get_provision(
        self, title_id: str, provision: str, as_of: date | None = None
    ) -> SearchHit | None:
        if title_id.strip().casefold() != self.record.title_id.casefold():
            return None
        if provision.strip().casefold() != self.record.provision.casefold():
            return None
        return SearchHit(record=self.record, alignment=self.alignment, score=1.0)

    def find_defined_term(
        self, term: str, title_id: str | None = None, as_of: date | None = None
    ) -> list[SearchHit]:
        del title_id, as_of
        if term.strip().casefold() != "authority":
            return []
        return [SearchHit(record=self.record, alignment=self.alignment, score=1.0)]


class FakeOperations:
    def __init__(self, record: ProvisionRecord) -> None:
        self.repository = FakeRepository([record])
        self.retrieval_service = FakeRetrieval(record)
        self.calls: list[object] = []
        self.index_error: Exception | None = None
        self.doctor_result: dict[str, object] = {
            "ok": True,
            "checks": [{"name": "all", "ok": True, "message": "healthy"}],
        }

    def ingest(self, settings: Settings) -> IngestionReport:
        self.calls.append(("ingest", settings.root))
        return IngestionReport(source_count=1, record_count=1, alignment_count=1)

    def index(self, settings: Settings) -> IndexMetadata:
        self.calls.append(("index", settings.root))
        if self.index_error is not None:
            raise self.index_error
        return IndexMetadata(
            collection="customs_legislation",
            dense_model=settings.dense_model,
            sparse_model=settings.sparse_model,
            corpus_checksum="sha256:" + "a" * 64,
            record_count=1,
            built_at=datetime(2026, 7, 16, tzinfo=UTC),
        )

    @contextmanager
    def retrieval(self, settings: Settings) -> Iterator[RetrievalBundle]:
        self.calls.append(("retrieval", settings.root))
        yield RetrievalBundle(self.repository, self.retrieval_service)

    def doctor(self, settings: Settings) -> dict[str, object]:
        self.calls.append(("doctor", settings.root))
        return self.doctor_result

    def serve(self, settings: Settings, host: str, port: int) -> None:
        self.calls.append(("serve", settings.root, host, port))


@pytest.fixture
def configured_cli(tmp_path: Path) -> tuple[object, FakeOperations, Settings]:
    settings = Settings.from_root(tmp_path)
    operations = FakeOperations(make_record())
    return create_cli(settings, operations=operations), operations, settings


def test_cli_exposes_exactly_the_ten_approved_commands(
    configured_cli: tuple[object, FakeOperations, Settings],
) -> None:
    app, _, _ = configured_cli
    command = get_command(app)  # type: ignore[arg-type]

    assert set(command.commands) == {
        "ingest",
        "index",
        "build",
        "search",
        "get",
        "find-term",
        "list-sources",
        "eval",
        "doctor",
        "serve",
    }


def test_cli_search_json_is_flat_enriched_and_preserves_tariff_warning(
    configured_cli: tuple[object, FakeOperations, Settings],
) -> None:
    app, operations, _ = configured_cli

    result = CliRunner().invoke(
        app,  # type: ignore[arg-type]
        [
            "search",
            "authority to deal",
            "--title-id",
            "C1901A00006",
            "--as-of",
            "2026-07-01",
            "--top-k",
            "3",
            "--include-non-operative",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["hits"][0]["provision"] == "71AAAI"
    assert payload["hits"][0]["pdf_page_start"] == 212
    assert "C2026A00059" in payload["warnings"][0]
    assert result.stderr == ""
    assert operations.retrieval_service.search_calls == [
        {
            "query": "authority to deal",
            "title_ids": ["C1901A00006"],
            "as_of": date(2026, 7, 1),
            "top_k": 3,
            "operative_only": False,
        }
    ]


def test_cli_exact_and_source_commands_return_json_models(
    configured_cli: tuple[object, FakeOperations, Settings],
) -> None:
    app, _, _ = configured_cli
    runner = CliRunner()

    exact = runner.invoke(
        app,  # type: ignore[arg-type]
        ["get", "C1901A00006", "71AAAI", "--as-of", "2026-03-28", "--json"],
    )
    term = runner.invoke(
        app,  # type: ignore[arg-type]
        ["find-term", "authority", "--title-id", "C1901A00006", "--json"],
    )
    sources = runner.invoke(app, ["list-sources", "--json"])  # type: ignore[arg-type]

    assert json.loads(exact.stdout)["provision"] == "71AAAI"
    assert json.loads(term.stdout)[0]["chunk_id"].endswith(":c1")
    assert json.loads(sources.stdout)[0]["source_id"] == "c2026c00161-v1"
    assert exact.exit_code == term.exit_code == sources.exit_code == 0


@pytest.mark.parametrize(
    "arguments, expected",
    [
        (["search", "goods", "--as-of", "not-a-date", "--json"], "YYYY-MM-DD"),
        (["search", "goods", "--as-of", "20260701", "--json"], "YYYY-MM-DD"),
        (["search", "goods", "--top-k", "0", "--json"], "top-k"),
        (["eval", "--min-pass-rate", "0", "--json"], "min-pass-rate"),
    ],
)
def test_cli_validation_errors_use_stderr_without_machine_stdout(
    configured_cli: tuple[object, FakeOperations, Settings],
    arguments: list[str],
    expected: str,
) -> None:
    app, _, _ = configured_cli

    result = CliRunner().invoke(app, arguments)  # type: ignore[arg-type]

    assert result.exit_code != 0
    assert result.stdout == ""
    assert expected.casefold() in unstyle(result.stderr).casefold()


def test_build_runs_ingest_then_index_and_owner_error_is_only_on_stderr(
    configured_cli: tuple[object, FakeOperations, Settings],
) -> None:
    app, operations, _ = configured_cli
    operations.index_error = IndexOwnershipError("stop serve, then retry index")

    result = CliRunner().invoke(app, ["build", "--json"])  # type: ignore[arg-type]

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "stop serve" in result.stderr
    assert [call[0] for call in operations.calls] == ["ingest", "index"]


def test_ingest_and_index_emit_only_completed_json(
    configured_cli: tuple[object, FakeOperations, Settings],
) -> None:
    app, operations, _ = configured_cli
    runner = CliRunner()

    ingested = runner.invoke(app, ["ingest", "--json"])  # type: ignore[arg-type]
    indexed = runner.invoke(app, ["index", "--json"])  # type: ignore[arg-type]

    assert json.loads(ingested.stdout)["record_count"] == 1
    assert json.loads(indexed.stdout)["collection"] == "customs_legislation"
    assert [call[0] for call in operations.calls] == ["ingest", "index"]


def test_eval_exits_nonzero_below_threshold_and_reports_every_case(
    configured_cli: tuple[object, FakeOperations, Settings],
) -> None:
    app, _, settings = configured_cli
    eval_path = settings.root / "eval/smoke.jsonl"
    eval_path.parent.mkdir(parents=True)
    eval_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "query": "authority",
                        "expected_title_id": "C1901A00006",
                        "expected_provision": "71AAAI",
                        "max_rank": 3,
                    }
                ),
                json.dumps(
                    {
                        "query": "wrong expected result",
                        "expected_title_id": "F2015L00375",
                        "expected_provision": "4",
                        "max_rank": 3,
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    failed = CliRunner().invoke(app, ["eval", "--json"])  # type: ignore[arg-type]
    accepted = CliRunner().invoke(
        app, ["eval", "--min-pass-rate", "0.5", "--json"]  # type: ignore[arg-type]
    )

    assert failed.exit_code == 1
    assert json.loads(failed.stdout)["pass_rate"] == 0.5
    assert len(json.loads(failed.stdout)["cases"]) == 2
    assert accepted.exit_code == 0


def test_serve_forwards_options_and_warns_for_non_loopback_binding(
    configured_cli: tuple[object, FakeOperations, Settings],
) -> None:
    app, operations, settings = configured_cli

    result = CliRunner().invoke(
        app, ["serve", "--host", "0.0.0.0", "--port", "8123"]  # type: ignore[arg-type]
    )

    assert result.exit_code == 0
    assert result.stdout == ""
    assert "no authentication" in result.stderr.casefold()
    assert operations.calls == [("serve", settings.root, "0.0.0.0", 8123)]


def test_default_serve_leaves_the_single_owner_lease_to_api_lifespan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []

    class FakeDatabase:
        def __init__(self, _path: Path) -> None:
            events.append("database")

        def migrate(self) -> None:
            events.append("migrate")

        def close(self) -> None:
            events.append("database-close")

    class FakeStore:
        def __init__(self, _settings: Settings) -> None:
            events.append("store")

        def claim_owner(self, _role: str) -> object:
            raise AssertionError("CLI must not acquire a nested server owner lease")

        def close(self) -> None:
            events.append("store-close")

    monkeypatch.setattr(cli_module, "Database", FakeDatabase)
    monkeypatch.setattr(
        cli_module.CorpusRepository,
        "load",
        lambda *_args: FakeRepository([make_record()]),
    )
    monkeypatch.setattr(cli_module, "QdrantHybridStore", FakeStore)
    monkeypatch.setattr(cli_module, "RetrievalService", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(cli_module, "CodexRunner", lambda _settings: object())
    monkeypatch.setattr(api_module, "create_app", lambda *_args: "asgi-app")

    import uvicorn

    monkeypatch.setattr(
        uvicorn,
        "run",
        lambda app, *, host, port: events.append(f"run:{app}:{host}:{port}"),
    )

    cli_module.DefaultCommandOperations().serve(
        Settings.from_root(tmp_path), "127.0.0.1", 8000
    )

    assert "run:asgi-app:127.0.0.1:8000" in events
    assert events[-2:] == ["store-close", "database-close"]


def test_doctor_reports_missing_stale_codex_and_live_owner_states(tmp_path: Path) -> None:
    settings = Settings.from_root(tmp_path)
    missing = doctor_report(
        settings,
        codex_probe=lambda: (False, "Codex executable not found"),
    )
    missing_checks = {item["name"]: item for item in missing["checks"]}

    assert missing["ok"] is False
    assert missing_checks["manifest_inputs"]["ok"] is False
    assert missing_checks["normalized_corpus"]["ok"] is False
    assert missing_checks["index_metadata"]["ok"] is False
    assert missing_checks["frontend"]["ok"] is False
    assert missing_checks["codex_cli"]["message"] == "Codex executable not found"

    record = make_record()
    alignment = make_alignment(record)
    _write_jsonl(settings.normalized_path, [record])
    _write_jsonl(settings.alignment_path, [alignment])
    settings.index_metadata_path.parent.mkdir(parents=True, exist_ok=True)
    settings.index_metadata_path.write_text(
        IndexMetadata(
            collection=settings.collection_name,
            dense_model=settings.dense_model,
            sparse_model=settings.sparse_model,
            corpus_checksum="sha256:" + "0" * 64,
            record_count=1,
            built_at=datetime(2026, 7, 16, tzinfo=UTC),
        ).model_dump_json(),
        encoding="utf-8",
    )
    owner_path = settings.qdrant_path.with_name(f"{settings.qdrant_path.name}.owner.json")
    owner_path.parent.mkdir(parents=True, exist_ok=True)
    owner_path.write_text(
        json.dumps({"pid": os.getpid(), "started_at": "now", "role": "server"}),
        encoding="utf-8",
    )

    stale = doctor_report(settings, codex_probe=lambda: (True, "Codex flags available"))
    stale_checks = {item["name"]: item for item in stale["checks"]}

    assert stale_checks["normalized_corpus"]["ok"] is True
    assert stale_checks["pdf_alignment"]["ok"] is True
    assert stale_checks["index_metadata"]["ok"] is False
    assert "stale" in stale_checks["index_metadata"]["message"].casefold()
    assert stale_checks["qdrant_owner"]["ok"] is False
    assert "PID" in stale_checks["qdrant_owner"]["message"]
    assert "retry `uv run customs-rag doctor`" in stale_checks["qdrant_owner"]["message"]


def test_doctor_detects_manifest_input_checksum_drift(tmp_path: Path) -> None:
    settings = Settings.from_root(tmp_path)
    raw = settings.root / "corpus/raw"
    raw.mkdir(parents=True)
    docx = raw / "source.docx"
    pdf = raw / "source.pdf"
    docx.write_bytes(b"original docx")
    pdf.write_bytes(b"pdf")
    settings.manifest_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "documents": [
                    {
                        "title": "Instrument",
                        "title_id": "A",
                        "register_id": "A1",
                        "effective_from": "2026-01-01",
                        "source_page": "https://example.test",
                        "volumes": [
                            {
                                "volume": 1,
                                "docx": "raw/source.docx",
                                "pdf": "raw/source.pdf",
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    settings.report_path.parent.mkdir(parents=True, exist_ok=True)
    settings.report_path.write_text(
        IngestionReport(
            source_count=1,
            record_count=1,
            alignment_count=1,
            input_checksums={
                "raw/source.docx": _checksum(docx.read_bytes()),
                "raw/source.pdf": _checksum(pdf.read_bytes()),
            },
        ).model_dump_json(),
        encoding="utf-8",
    )
    docx.write_bytes(b"changed docx")

    report = doctor_report(settings, codex_probe=lambda: (True, "ok"))
    check = {item["name"]: item for item in report["checks"]}["manifest_inputs"]

    assert check["ok"] is False
    assert "checksum" in check["message"].casefold()


def test_codex_probe_requires_structured_flags_on_initial_and_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Completed:
        returncode = 0
        stderr = ""

        def __init__(self, stdout: str) -> None:
            self.stdout = stdout

    initial = (
        "--json --ignore-user-config --output-schema "
        "--sandbox --skip-git-repo-check"
    )
    resume_missing_schema = "--json --ignore-user-config"
    monkeypatch.setattr(cli_module.shutil, "which", lambda _name: "/usr/bin/codex")
    monkeypatch.setattr(
        cli_module.subprocess,
        "run",
        lambda command, **_kwargs: Completed(
            resume_missing_schema if "resume" in command else initial
        ),
    )

    ok, message = cli_module._probe_codex()

    assert ok is False
    assert "--output-schema" in message


def _write_jsonl(path: Path, items: Sequence[object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(f"{item.model_dump_json()}\n" for item in items),  # type: ignore[attr-defined]
        encoding="utf-8",
    )


def _checksum(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()
