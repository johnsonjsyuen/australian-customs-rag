"""Command-line adapters for building and querying the customs-law corpus."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import shutil
import subprocess
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, NoReturn, Protocol, TypedDict, TypeVar, cast

import typer
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from customs_rag.codex_runner import CodexRunner
from customs_rag.database import Database
from customs_rag.docx_parser import DocxParser
from customs_rag.index import (
    QdrantHybridStore,
    calculate_corpus_checksum,
    make_index_metadata,
)
from customs_rag.ingest import ingest_manifest
from customs_rag.models import (
    IndexMetadata,
    IngestionReport,
    ProvisionRecord,
    SearchHit,
    SearchResponse,
    SourceVersion,
)
from customs_rag.pdf_aligner import PdfAligner
from customs_rag.repository import CorpusRepository
from customs_rag.service import RetrievalService
from customs_rag.settings import Settings


class RepositoryView(Protocol):
    @property
    def records(self) -> Sequence[ProvisionRecord]: ...

    def get_chunk(self, chunk_id: str) -> ProvisionRecord | None: ...

    def list_sources(self) -> list[SourceVersion]: ...


class RetrievalView(Protocol):
    def search(
        self,
        query: str,
        title_ids: list[str] | None = None,
        as_of: date | None = None,
        top_k: int = 8,
        operative_only: bool = True,
    ) -> SearchResponse: ...

    def get_provision(
        self,
        title_id: str,
        provision: str,
        as_of: date | None = None,
    ) -> SearchHit | None: ...

    def find_defined_term(
        self,
        term: str,
        title_id: str | None = None,
        as_of: date | None = None,
    ) -> list[SearchHit]: ...


@dataclass(frozen=True)
class RetrievalBundle:
    """Resources shared by one short-lived read command."""

    repository: RepositoryView
    service: RetrievalView


class CommandOperations(Protocol):
    def ingest(self, settings: Settings) -> IngestionReport: ...

    def index(self, settings: Settings) -> IndexMetadata: ...

    def retrieval(self, settings: Settings) -> AbstractContextManager[RetrievalBundle]: ...

    def doctor(self, settings: Settings) -> dict[str, object]: ...

    def serve(self, settings: Settings, host: str, port: int) -> None: ...


class DoctorCheck(TypedDict):
    name: str
    ok: bool
    message: str


class _EvaluationCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1)
    expected_title_id: str = Field(min_length=1)
    expected_provision: str = Field(min_length=1)
    max_rank: int = Field(ge=1, le=25)
    title_ids: list[str] | None = None
    as_of: date | None = None
    operative_only: bool = True


CodexProbe = Callable[[], tuple[bool, str]]
ResultT = TypeVar("ResultT")


class DefaultCommandOperations:
    """Production wiring kept behind the command adapter boundary."""

    def ingest(self, settings: Settings) -> IngestionReport:
        return ingest_manifest(settings, DocxParser(), PdfAligner())

    def index(self, settings: Settings) -> IndexMetadata:
        repository = CorpusRepository.load(
            settings.normalized_path,
            settings.alignment_path,
        )
        store = QdrantHybridStore(settings)
        try:
            metadata = make_index_metadata(settings, len(repository.records))
            store.build(repository.records, metadata)
            return metadata
        finally:
            store.close()

    @contextmanager
    def retrieval(self, settings: Settings) -> Iterator[RetrievalBundle]:
        repository = CorpusRepository.load(
            settings.normalized_path,
            settings.alignment_path,
        )
        store = QdrantHybridStore(settings)
        service = RetrievalService(
            repository,
            store,
            context_limit=settings.context_limit,
        )
        try:
            yield RetrievalBundle(repository, service)
        finally:
            store.close()

    def doctor(self, settings: Settings) -> dict[str, object]:
        return doctor_report(settings)

    def serve(self, settings: Settings, host: str, port: int) -> None:
        # Lazy imports keep read-only CLI/MCP use independent of the web surface.
        import uvicorn

        from customs_rag.api import create_app

        database = Database(settings.database_path)
        store: QdrantHybridStore | None = None
        try:
            database.migrate()
            repository = CorpusRepository.load(
                settings.normalized_path,
                settings.alignment_path,
            )
            store = QdrantHybridStore(settings)
            retrieval = RetrievalService(
                repository,
                store,
                context_limit=settings.context_limit,
            )
            runner = CodexRunner(settings)
            application = create_app(settings, database, retrieval, runner)
            uvicorn.run(application, host=host, port=port)
        finally:
            if store is not None:
                store.close()
            database.close()


def create_cli(
    settings: Settings | None = None,
    *,
    operations: CommandOperations | None = None,
) -> typer.Typer:
    """Create the ten-command Typer application with injectable wiring."""

    command_settings = settings
    active_operations = operations or DefaultCommandOperations()
    application = typer.Typer(
        name="customs-rag",
        help="Build and query the Australian customs legislation corpus.",
        no_args_is_help=True,
        add_completion=False,
    )

    def current_settings() -> Settings:
        return command_settings or Settings.from_root(Path.cwd())

    @application.command("ingest")
    def ingest_command(
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
    ) -> None:
        """Parse and align every source in the checked-in manifest."""

        report = _execute(lambda: active_operations.ingest(current_settings()))
        _emit_model(report, json_output, f"Ingested {report.record_count} records.")

    @application.command("index")
    def index_command(
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
    ) -> None:
        """Build and safely activate the local hybrid index."""

        metadata = _execute(lambda: active_operations.index(current_settings()))
        _emit_model(metadata, json_output, f"Indexed {metadata.record_count} records.")

    @application.command("build")
    def build_command(
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
    ) -> None:
        """Ingest all sources, then build the index if ingestion succeeds."""

        def build_all() -> tuple[IngestionReport, IndexMetadata]:
            active = current_settings()
            report = active_operations.ingest(active)
            metadata = active_operations.index(active)
            return report, metadata

        report, metadata = _execute(build_all)
        payload = {
            "ingestion": report.model_dump(mode="json"),
            "index": metadata.model_dump(mode="json"),
        }
        _emit(payload, json_output, f"Built {metadata.record_count} indexed records.")

    @application.command("search")
    def search_command(
        query: Annotated[str, typer.Argument(help="Question or search phrase.")],
        title_ids: Annotated[
            list[str] | None,
            typer.Option("--title-id", help="Repeat to restrict instrument title IDs."),
        ] = None,
        as_of: Annotated[
            str | None,
            typer.Option("--as-of", help="Inclusive research date (YYYY-MM-DD)."),
        ] = None,
        top_k: Annotated[
            int,
            typer.Option("--top-k", min=1, max=25, help="Number of results (1-25)."),
        ] = 8,
        include_non_operative: Annotated[
            bool,
            typer.Option("--include-non-operative", help="Include endnotes and other material."),
        ] = False,
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
    ) -> None:
        """Run hybrid dense-plus-BM25 legislation search."""

        research_date = _date_or_exit(as_of)

        def run_search() -> SearchResponse:
            with active_operations.retrieval(current_settings()) as resources:
                return resources.service.search(
                    query,
                    title_ids=title_ids,
                    as_of=research_date,
                    top_k=top_k,
                    operative_only=not include_non_operative,
                )

        response = _execute(run_search)
        payload = _search_payload(response)
        summary = _search_summary(response)
        _emit(payload, json_output, summary)

    @application.command("get")
    def get_command(
        title_id: Annotated[str, typer.Argument(help="Federal Register title ID.")],
        provision: Annotated[str, typer.Argument(help="Exact section, regulation, or item.")],
        as_of: Annotated[
            str | None,
            typer.Option("--as-of", help="Inclusive research date (YYYY-MM-DD)."),
        ] = None,
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
    ) -> None:
        """Get one complete exact provision."""

        research_date = _date_or_exit(as_of)

        def lookup() -> SearchHit:
            with active_operations.retrieval(current_settings()) as resources:
                hit = resources.service.get_provision(title_id, provision, research_date)
            if hit is None:
                raise LookupError(f"provision not found: {title_id} {provision}")
            return hit

        hit = _execute(lookup)
        payload = _hit_payload(hit)
        _emit(payload, json_output, f"{hit.record.title} {hit.record.provision}\n{hit.record.text}")

    @application.command("find-term")
    def find_term_command(
        term: Annotated[str, typer.Argument(help="Exact defined term.")],
        title_id: Annotated[
            str | None,
            typer.Option("--title-id", help="Restrict to one instrument title ID."),
        ] = None,
        as_of: Annotated[
            str | None,
            typer.Option("--as-of", help="Inclusive research date (YYYY-MM-DD)."),
        ] = None,
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
    ) -> None:
        """Find exact definition records."""

        research_date = _date_or_exit(as_of)

        def find() -> list[SearchHit]:
            with active_operations.retrieval(current_settings()) as resources:
                return resources.service.find_defined_term(term, title_id, research_date)

        hits = _execute(find)
        payload = [_hit_payload(hit) for hit in hits]
        _emit(payload, json_output, f"Found {len(hits)} definition record(s).")

    @application.command("list-sources")
    def list_sources_command(
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
    ) -> None:
        """List downloaded legislation versions and PDF volumes."""

        def sources() -> list[SourceVersion]:
            with active_operations.retrieval(current_settings()) as resources:
                return resources.repository.list_sources()

        source_versions = _execute(sources)
        payload = [source.model_dump(mode="json") for source in source_versions]
        summary = "\n".join(
            f"{source.source_id}: {source.title} ({source.register_id})"
            for source in source_versions
        )
        _emit(payload, json_output, summary)

    @application.command("eval")
    def eval_command(
        min_pass_rate: Annotated[
            float,
            typer.Option("--min-pass-rate", help="Required fraction above zero through one."),
        ] = 1.0,
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
    ) -> None:
        """Run checked-in deterministic retrieval smoke cases."""

        if not 0 < min_pass_rate <= 1:
            _usage_error("min-pass-rate must be greater than zero and at most one")
        active = current_settings()
        cases = _execute(lambda: _load_evaluation_cases(active.root / "eval/smoke.jsonl"))

        def evaluate() -> dict[str, object]:
            results: list[dict[str, object]] = []
            with active_operations.retrieval(active) as resources:
                for case in cases:
                    response = resources.service.search(
                        case.query,
                        title_ids=case.title_ids,
                        as_of=case.as_of,
                        top_k=case.max_rank,
                        operative_only=case.operative_only,
                    )
                    rank = _expected_rank(response, case)
                    results.append(
                        {
                            "query": case.query,
                            "expected_title_id": case.expected_title_id,
                            "expected_provision": case.expected_provision,
                            "max_rank": case.max_rank,
                            "rank": rank,
                            "passed": rank is not None and rank <= case.max_rank,
                            "warnings": response.warnings,
                        }
                    )
            passed = sum(bool(item["passed"]) for item in results)
            return {
                "passed": passed,
                "total": len(results),
                "pass_rate": passed / len(results),
                "minimum_pass_rate": min_pass_rate,
                "cases": results,
            }

        report = _execute(evaluate)
        _emit(
            report,
            json_output,
            f"Retrieval evaluation: {report['passed']}/{report['total']} passed.",
        )
        if cast(float, report["pass_rate"]) < min_pass_rate:
            raise typer.Exit(1)

    @application.command("doctor")
    def doctor_command(
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
    ) -> None:
        """Check inputs, generated artifacts, runtime tools, and ownership."""

        report = _execute(lambda: active_operations.doctor(current_settings()))
        checks = cast(list[dict[str, object]], report["checks"])
        summary = "\n".join(
            f"{'OK' if check['ok'] else 'FAIL'} {check['name']}: {check['message']}"
            for check in checks
        )
        _emit(report, json_output, summary)
        if not bool(report["ok"]):
            raise typer.Exit(1)

    @application.command("serve")
    def serve_command(
        host: Annotated[str, typer.Option("--host", help="Bind host.")] = "127.0.0.1",
        port: Annotated[
            int,
            typer.Option("--port", min=1, max=65535, help="Bind port."),
        ] = 8000,
    ) -> None:
        """Run the trusted single-user web application."""

        if not _is_loopback(host):
            typer.echo(
                "warning: v1 has no authentication; use only a trusted network "
                "or an authenticated reverse proxy.",
                err=True,
            )
        _execute(lambda: active_operations.serve(current_settings(), host, port))

    return application


def doctor_report(
    settings: Settings,
    *,
    codex_probe: CodexProbe | None = None,
) -> dict[str, object]:
    """Return a comprehensive, non-throwing runtime readiness report."""

    checks = [
        _checked("manifest_inputs", lambda: _check_manifest_inputs(settings)),
        _checked("normalized_corpus", lambda: _check_normalized(settings)),
        _checked("pdf_alignment", lambda: _check_alignment(settings)),
        _checked("index_metadata", lambda: _check_index(settings)),
        _checked("sqlite_migration", lambda: _check_database(settings)),
        _checked("frontend", lambda: _check_frontend(settings)),
        _checked("codex_cli", codex_probe or _probe_codex),
        _checked("qdrant_owner", lambda: _check_qdrant_owner(settings)),
    ]
    return {"ok": all(check["ok"] for check in checks), "checks": checks}


def _check_manifest_inputs(settings: Settings) -> tuple[bool, str]:
    raw_manifest = json.loads(settings.manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw_manifest, dict) or raw_manifest.get("schema_version") != 1:
        return False, "manifest schema_version must be 1"
    documents = raw_manifest.get("documents")
    if not isinstance(documents, list) or not documents:
        return False, "manifest has no documents"
    corpus_root = settings.manifest_path.parent.resolve()
    paths: dict[str, Path] = {}
    for document in documents:
        if not isinstance(document, dict):
            return False, "manifest document is not an object"
        volumes = document.get("volumes")
        if not isinstance(volumes, list) or not volumes:
            return False, "manifest document has no volumes"
        for volume in volumes:
            if not isinstance(volume, dict):
                return False, "manifest volume is not an object"
            for key in ("docx", "pdf"):
                relative = volume.get(key)
                if not isinstance(relative, str) or not relative:
                    return False, f"manifest volume has no {key} path"
                candidate = (corpus_root / relative).resolve(strict=True)
                candidate.relative_to(corpus_root)
                if not candidate.is_file():
                    return False, f"manifest input is not a file: {relative}"
                paths[relative] = candidate
    report = IngestionReport.model_validate_json(
        settings.report_path.read_text(encoding="utf-8")
    )
    if set(report.input_checksums) != set(paths):
        return False, "ingestion report checksums do not cover every manifest input"
    for relative, path in sorted(paths.items()):
        if report.input_checksums[relative] != _sha256_path(path):
            return False, f"manifest input checksum is stale: {relative}"
    return True, f"{len(paths)} source files match ingestion checksums"


def _check_normalized(settings: Settings) -> tuple[bool, str]:
    repository = CorpusRepository.load(settings.normalized_path, settings.alignment_path)
    if not repository.records:
        return False, "normalized corpus has no records"
    return True, f"{len(repository.records)} validated records"


def _check_alignment(settings: Settings) -> tuple[bool, str]:
    repository = CorpusRepository.load(settings.normalized_path, settings.alignment_path)
    operative = [record for record in repository.records if record.operative]
    if not operative:
        return False, "normalized corpus has no operative records"
    mapped = sum(
        1
        for record in operative
        if (
            (alignment := repository.alignment_for(record.chunk_id)) is not None
            and alignment.pdf_page_start is not None
        )
    )
    coverage = mapped / len(operative)
    if coverage < 0.90:
        return False, f"operative PDF alignment coverage is {coverage:.1%}; require at least 90%"
    return True, f"operative PDF alignment coverage is {coverage:.1%}"


def _check_index(settings: Settings) -> tuple[bool, str]:
    metadata = IndexMetadata.model_validate_json(
        settings.index_metadata_path.read_text(encoding="utf-8")
    )
    expected_fields = (
        (metadata.collection, settings.collection_name, "collection"),
        (metadata.dense_model, settings.dense_model, "dense model"),
        (metadata.sparse_model, settings.sparse_model, "sparse model"),
    )
    for actual, expected, label in expected_fields:
        if actual != expected:
            return False, f"index {label} does not match settings"
    actual_checksum = calculate_corpus_checksum(settings.normalized_path)
    if metadata.corpus_checksum != actual_checksum:
        return False, "index metadata checksum is stale for normalized corpus"
    record_count = sum(
        1
        for line in settings.normalized_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )
    if metadata.record_count != record_count:
        return False, "index metadata record count is stale"
    if not settings.qdrant_path.is_dir():
        return False, "embedded Qdrant directory is missing; run `uv run customs-rag index`"
    return True, f"index metadata matches {record_count} normalized records"


def _check_database(settings: Settings) -> tuple[bool, str]:
    database = Database(settings.database_path)
    try:
        database.migrate()
    finally:
        database.close()
    return True, "SQLite migrations apply successfully"


def _check_frontend(settings: Settings) -> tuple[bool, str]:
    index_path = settings.frontend_dist_path / "index.html"
    assets = settings.frontend_dist_path / "assets"
    if not index_path.is_file():
        return False, "compiled frontend index.html is missing"
    if not assets.is_dir() or not any(path.is_file() for path in assets.iterdir()):
        return False, "compiled frontend assets are missing"
    return True, "compiled frontend is present"


def _probe_codex() -> tuple[bool, str]:
    executable = shutil.which("codex")
    if executable is None:
        return False, "Codex executable not found on PATH"
    commands = (
        (
            "initial exec",
            [executable, "exec", "--help"],
            (
                "--json",
                "--ignore-user-config",
                "--output-schema",
                "--sandbox",
                "--skip-git-repo-check",
            ),
        ),
        (
            "resume exec",
            [executable, "exec", "resume", "--help"],
            ("--json", "--ignore-user-config", "--output-schema"),
        ),
    )
    for label, command, required in commands:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if completed.returncode != 0:
            return False, f"Codex help command failed: {' '.join(command[1:])}"
        help_text = completed.stdout + completed.stderr
        missing = [flag for flag in required if flag not in help_text]
        if missing:
            return False, (
                f"Codex {label} is missing required flags: {', '.join(missing)}"
            )
    return True, "Codex executable exposes constrained exec/resume flags"


def _check_qdrant_owner(settings: Settings) -> tuple[bool, str]:
    marker = settings.qdrant_path.with_name(f"{settings.qdrant_path.name}.owner.json")
    if not marker.exists():
        return True, "no live embedded-Qdrant owner marker"
    try:
        raw = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return False, f"owner marker is unreadable: {error}"
    if not isinstance(raw, dict) or not isinstance(raw.get("pid"), int):
        return False, "owner marker has no valid PID"
    pid = cast(int, raw["pid"])
    if _pid_alive(pid):
        return (
            False,
            f"embedded Qdrant is owned by live {raw.get('role', 'server')} PID {pid}; "
            "stop `uv run customs-rag serve`, then retry `uv run customs-rag doctor`",
        )
    return True, f"owner marker PID {pid} is stale and may be replaced"


def _checked(name: str, check: Callable[[], tuple[bool, str]]) -> DoctorCheck:
    try:
        ok, message = check()
    except Exception as error:
        return {"name": name, "ok": False, "message": str(error)}
    return {"name": name, "ok": ok, "message": message}


def _execute(operation: Callable[[], ResultT]) -> ResultT:
    try:
        return operation()
    except Exception as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(1) from None


def _emit_model(model: BaseModel, json_output: bool, summary: str) -> None:
    _emit(model.model_dump(mode="json"), json_output, summary)


def _emit(payload: object, json_output: bool, summary: str) -> None:
    if json_output:
        typer.echo(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return
    if summary:
        typer.echo(summary)


def _search_payload(response: SearchResponse) -> dict[str, object]:
    return {
        "query": response.query,
        "hits": [_hit_payload(hit) for hit in response.hits],
        "warnings": response.warnings,
    }


def _hit_payload(hit: SearchHit) -> dict[str, object]:
    payload = cast(dict[str, object], hit.record.model_dump(mode="json"))
    payload["score"] = hit.score
    if hit.alignment is None:
        payload.update(
            {
                "pdf_page_start": None,
                "pdf_page_end": None,
                "highlight_quote": None,
                "alignment_confidence": None,
            }
        )
    else:
        alignment = hit.alignment.model_dump(mode="json")
        payload.update(alignment)
    return payload


def _search_summary(response: SearchResponse) -> str:
    lines = [
        f"{position}. {hit.record.title} {hit.record.provision} — {hit.record.heading}"
        for position, hit in enumerate(response.hits, start=1)
    ]
    lines.extend(f"WARNING: {warning}" for warning in response.warnings)
    return "\n".join(lines) if lines else "No matching legislation found."


def _date_or_exit(value: str | None) -> date | None:
    if value is None:
        return None
    normalized = value.strip()
    try:
        parsed = date.fromisoformat(normalized)
    except ValueError:
        _usage_error("as-of must use YYYY-MM-DD")
    if parsed.isoformat() != normalized:
        _usage_error("as-of must use YYYY-MM-DD")
    return parsed


def _usage_error(message: str) -> NoReturn:
    typer.echo(f"error: {message}", err=True)
    raise typer.Exit(2)


def _load_evaluation_cases(path: Path) -> list[_EvaluationCase]:
    cases: list[_EvaluationCase] = []
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                cases.append(_EvaluationCase.model_validate_json(line))
            except (ValidationError, ValueError) as error:
                raise ValueError(
                    f"invalid evaluation case at {path}:{line_number}: {error}"
                ) from error
    if not cases:
        raise ValueError(f"evaluation file has no cases: {path}")
    return cases


def _expected_rank(response: SearchResponse, case: _EvaluationCase) -> int | None:
    expected_title = case.expected_title_id.strip().casefold()
    expected_provision = case.expected_provision.strip().casefold()
    for rank, hit in enumerate(response.hits, start=1):
        if (
            hit.record.title_id.strip().casefold() == expected_title
            and hit.record.provision.strip().casefold() == expected_provision
        ):
            return rank
    return None


def _is_loopback(host: str) -> bool:
    normalized = host.strip().strip("[]").casefold()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return f"sha256:{digest.hexdigest()}"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


app = create_cli()
