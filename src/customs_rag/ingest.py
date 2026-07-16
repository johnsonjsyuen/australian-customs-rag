"""Validated, all-sources-first ingestion into durable normalized artifacts."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PureWindowsPath
from typing import Literal, Protocol, Self
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from customs_rag.models import (
    IngestionReport,
    IngestionWarning,
    InstrumentKind,
    PdfAlignment,
    ProvisionRecord,
    SourceVersion,
    source_id_for,
)
from customs_rag.settings import Settings


class IngestionError(RuntimeError):
    """Raised when corpus inputs cannot safely produce a complete artifact set."""


class ProvisionParser(Protocol):
    def parse(self, path: Path, source: SourceVersion) -> list[ProvisionRecord]: ...


class ProvisionAligner(Protocol):
    def align(self, record: ProvisionRecord, pdf_path: Path) -> PdfAlignment: ...


class _ManifestModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class _ManifestVolume(_ManifestModel):
    volume: int = Field(ge=1)
    contents: str | None = None
    docx: str = Field(min_length=1)
    pdf: str = Field(min_length=1)
    docx_url: str | None = None
    pdf_url: str | None = None

    @field_validator("docx")
    @classmethod
    def require_docx_suffix(cls, value: str) -> str:
        if Path(value).suffix.casefold() != ".docx":
            raise ValueError("DOCX source path must have a .docx suffix")
        return value

    @field_validator("pdf")
    @classmethod
    def require_pdf_suffix(cls, value: str) -> str:
        if Path(value).suffix.casefold() != ".pdf":
            raise ValueError("PDF source path must have a .pdf suffix")
        return value


class _ManifestDocument(_ManifestModel):
    title: str = Field(min_length=1)
    title_id: str = Field(min_length=1)
    register_id: str = Field(min_length=1)
    compilation_number: str | None = None
    compilation_date: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    relevant_commencement_date: date | None = None
    version: Literal["as_made"] | None = None
    source_page: str = Field(min_length=1)
    unincorporated_amendment_register_ids: list[str] = Field(default_factory=list)
    volumes: list[_ManifestVolume] = Field(min_length=1)

    @model_validator(mode="after")
    def require_effective_date(self) -> Self:
        effective_from = self.effective_from or self.relevant_commencement_date
        if effective_from is None:
            raise ValueError(
                "effective_from or relevant_commencement_date is required"
            )
        if self.effective_to is not None and self.effective_to < effective_from:
            raise ValueError("effective_to must be on or after the effective date")
        volume_numbers = [volume.volume for volume in self.volumes]
        if len(volume_numbers) != len(set(volume_numbers)):
            raise ValueError("duplicate volume number")
        return self


class _Manifest(_ManifestModel):
    schema_version: Literal[1]
    documents: list[_ManifestDocument] = Field(min_length=1)


@dataclass(frozen=True)
class _ResolvedVolume:
    source: SourceVersion
    docx_path: Path
    pdf_path: Path
    docx_checksum_key: str
    pdf_checksum_key: str


def ingest_manifest(
    settings: Settings,
    parser: ProvisionParser,
    aligner: ProvisionAligner,
) -> IngestionReport:
    """Validate all sources, parse and align them, then replace all artifacts."""

    manifest = _load_manifest(settings.manifest_path)
    corpus_root = settings.manifest_path.parent.resolve()
    records: list[ProvisionRecord] = []
    alignments: list[PdfAlignment] = []
    warnings: list[IngestionWarning] = []
    checksums: dict[str, str] = {}
    chunk_ids: set[str] = set()
    source_ids: set[str] = set()
    source_count = 0

    for document in manifest.documents:
        for volume in document.volumes:
            source_count += 1
            resolved_volume = _source_version(corpus_root, document, volume)
            source = resolved_volume.source
            docx_path = resolved_volume.docx_path
            pdf_path = resolved_volume.pdf_path
            if source.source_id in source_ids:
                raise IngestionError(f"duplicate source id: {source.source_id}")
            source_ids.add(source.source_id)
            for relative, resolved in (
                (resolved_volume.docx_checksum_key, docx_path),
                (resolved_volume.pdf_checksum_key, pdf_path),
            ):
                if not resolved.is_file():
                    raise IngestionError(f"source file does not exist: {relative}")
                checksums[relative] = _sha256(resolved)

            parsed = parser.parse(docx_path, source)
            if not parsed:
                raise IngestionError(
                    f"no records were parsed from source {source.source_id}"
                )
            for position, record in enumerate(parsed):
                _validate_record_source(record, source)
                if record.chunk_id in chunk_ids:
                    raise IngestionError(f"duplicate chunk id: {record.chunk_id}")
                chunk_ids.add(record.chunk_id)
                alignment = aligner.align(record, pdf_path)
                if alignment.chunk_id != record.chunk_id:
                    raise IngestionError(
                        "alignment chunk id does not match record: "
                        f"{alignment.chunk_id} != {record.chunk_id}"
                    )
                portable_alignment = alignment.model_copy(
                    update={"source_pdf": source.source_pdf}
                )
                if portable_alignment.pdf_page_start is None:
                    warnings.append(
                        IngestionWarning(
                            code="pdf_alignment_missing",
                            message=f"No PDF page match for {record.chunk_id}",
                            source_path=source.source_pdf,
                            element_position=position,
                        )
                    )
                records.append(record)
                alignments.append(portable_alignment)

    if not any(record.operative for record in records):
        raise IngestionError("corpus contains no operative records")

    records.sort(key=lambda record: record.chunk_id)
    alignments.sort(key=lambda alignment: alignment.chunk_id)
    report = IngestionReport(
        source_count=source_count,
        record_count=len(records),
        alignment_count=len(alignments),
        warnings=warnings,
        input_checksums=dict(sorted(checksums.items())),
    )
    _atomic_write_artifacts(
        {
            settings.normalized_path: _jsonl_bytes(records),
            settings.alignment_path: _jsonl_bytes(alignments),
            settings.report_path: (report.model_dump_json(indent=2) + "\n").encode(),
        }
    )
    return report


def _load_manifest(path: Path) -> _Manifest:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return _Manifest.model_validate(raw)
    except (OSError, json.JSONDecodeError, ValidationError) as error:
        raise IngestionError(f"invalid manifest {path}: {error}") from error


def _source_version(
    corpus_root: Path,
    document: _ManifestDocument,
    volume: _ManifestVolume,
) -> _ResolvedVolume:
    docx_relative, docx_path = _portable_source_path(corpus_root, volume.docx)
    pdf_relative, pdf_path = _portable_source_path(corpus_root, volume.pdf)
    instrument_kind = _instrument_kind(document)
    effective_from = document.effective_from or document.relevant_commencement_date
    if effective_from is None:  # guarded by manifest validation
        raise IngestionError(f"source has no effective date: {document.register_id}")
    source = SourceVersion(
        source_id=source_id_for(document.register_id, volume.volume),
        title=document.title,
        title_id=document.title_id,
        register_id=document.register_id,
        compilation_number=document.compilation_number,
        compilation_date=document.compilation_date,
        effective_from=effective_from,
        effective_to=document.effective_to,
        volume=volume.volume,
        contents=volume.contents,
        source_docx=f"corpus/{docx_relative}",
        source_pdf=f"corpus/{pdf_relative}",
        source_url=document.source_page,
        docx_url=volume.docx_url,
        pdf_url=volume.pdf_url,
        unincorporated_amendment_register_ids=(
            document.unincorporated_amendment_register_ids
        ),
        instrument_kind=instrument_kind,
        amendment_status=(
            "unincorporated"
            if instrument_kind == "amending_act"
            else "not_applicable"
        ),
    )
    return _ResolvedVolume(
        source=source,
        docx_path=docx_path,
        pdf_path=pdf_path,
        docx_checksum_key=docx_relative,
        pdf_checksum_key=pdf_relative,
    )


def _instrument_kind(document: _ManifestDocument) -> InstrumentKind:
    if document.version == "as_made":
        return "amending_act"
    if document.title_id.upper().startswith("F"):
        return "regulation"
    if document.title_id.upper().startswith("C"):
        return "act"
    raise IngestionError(f"cannot classify instrument: {document.title_id}")


def _portable_source_path(corpus_root: Path, raw_path: str) -> tuple[str, Path]:
    windows_path = PureWindowsPath(raw_path)
    if "\\" in raw_path or windows_path.is_absolute() or windows_path.drive:
        raise IngestionError(f"invalid source path: {raw_path}")
    relative = Path(raw_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise IngestionError(f"source path resolves outside corpus: {raw_path}")
    resolved = (corpus_root / relative).resolve()
    try:
        resolved.relative_to(corpus_root)
    except ValueError as error:
        raise IngestionError(
            f"source path resolves outside corpus: {raw_path}"
        ) from error
    return relative.as_posix(), resolved


def _validate_record_source(record: ProvisionRecord, source: SourceVersion) -> None:
    expected = {
        "title": source.title,
        "title_id": source.title_id,
        "register_id": source.register_id,
        "compilation_number": source.compilation_number,
        "compilation_date": source.compilation_date,
        "effective_from": source.effective_from,
        "effective_to": source.effective_to,
        "volume": source.volume,
        "contents": source.contents,
        "source_docx": source.source_docx,
        "source_pdf": source.source_pdf,
        "source_url": source.source_url,
        "unincorporated_amendment_register_ids": (
            source.unincorporated_amendment_register_ids
        ),
        "instrument_kind": source.instrument_kind,
        "amendment_status": source.amendment_status,
    }
    for field_name, expected_value in expected.items():
        actual_value = getattr(record, field_name)
        if actual_value != expected_value:
            raise IngestionError(
                f"record source metadata mismatch for {record.chunk_id}: "
                f"{field_name}={actual_value!r}, expected {expected_value!r}"
            )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    return f"sha256:{digest.hexdigest()}"


def _jsonl_bytes(models: list[ProvisionRecord] | list[PdfAlignment]) -> bytes:
    return ("".join(f"{model.model_dump_json()}\n" for model in models)).encode()


def _atomic_write_artifacts(payloads: Mapping[Path, bytes]) -> None:
    if not payloads:
        raise ValueError("at least one artifact is required")
    parents = {target.parent for target in payloads}
    if len(parents) != 1:
        raise ValueError("artifacts must share one generation directory")

    published_directory = parents.pop()
    published_directory.parent.mkdir(parents=True, exist_ok=True)
    generation_root = published_directory.with_name(
        f".{published_directory.name}-generations"
    )
    if generation_root.is_symlink():
        raise IngestionError(f"generation root must not be a symlink: {generation_root}")
    if generation_root.exists() and not generation_root.is_dir():
        raise IngestionError(f"generation root is not a directory: {generation_root}")
    generation_root.mkdir(parents=True, exist_ok=True)
    try:
        generation_root.resolve().relative_to(published_directory.parent.resolve())
    except ValueError as error:
        raise IngestionError(
            f"generation root resolves outside artifact directory: {generation_root}"
        ) from error
    _fsync_directory(published_directory.parent)
    generation_id = uuid4().hex
    generation = generation_root / generation_id
    generation.mkdir()

    for target, payload in payloads.items():
        staged = generation / target.name
        with staged.open("wb") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
    _fsync_directory(generation)
    _fsync_directory(generation_root)

    temporary_link = published_directory.with_name(
        f".{published_directory.name}.{generation_id}.tmp"
    )
    relative_generation = os.path.relpath(generation, published_directory.parent)
    os.symlink(relative_generation, temporary_link, target_is_directory=True)
    legacy: Path | None = None
    try:
        if published_directory.exists() and not published_directory.is_symlink():
            if not published_directory.is_dir():
                raise IngestionError(
                    f"artifact path is not a directory: {published_directory}"
                )
            legacy = generation_root / f"legacy-{generation_id}"
            os.replace(published_directory, legacy)
        os.replace(temporary_link, published_directory)
        _fsync_directory(published_directory.parent)
    except BaseException:
        if (
            legacy is not None
            and legacy.exists()
            and not published_directory.exists()
            and not published_directory.is_symlink()
        ):
            os.replace(legacy, published_directory)
            _fsync_directory(published_directory.parent)
        raise
    finally:
        temporary_link.unlink(missing_ok=True)


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
