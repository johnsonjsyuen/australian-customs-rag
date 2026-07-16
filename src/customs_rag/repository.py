"""Validated, exact in-memory access to normalized legislation artifacts."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from customs_rag.models import (
    PdfAlignment,
    ProvisionRecord,
    SourceVersion,
    source_id_for,
)

ModelT = TypeVar("ModelT", bound=BaseModel)


def load_records(path: Path) -> list[ProvisionRecord]:
    """Load and validate normalized provision records from JSONL."""

    return _load_jsonl(path, ProvisionRecord)


def load_alignments(path: Path) -> list[PdfAlignment]:
    """Load and validate record-to-PDF alignments from JSONL."""

    return _load_jsonl(path, PdfAlignment)


def join_provision_children(children: Sequence[ProvisionRecord]) -> ProvisionRecord:
    """Return one complete provision assembled in deterministic child order."""

    if not children:
        raise ValueError("cannot join an empty provision")
    ordered = sorted(children, key=lambda record: (record.chunk_index, record.chunk_id))
    first = ordered[0]
    declared_counts = {record.chunk_count for record in ordered}
    if len(declared_counts) != 1:
        raise ValueError(f"inconsistent child counts for {first.provision}")
    declared_count = declared_counts.pop()
    actual_indices = [record.chunk_index for record in ordered]
    expected_indices = list(range(1, declared_count + 1))
    if actual_indices != expected_indices:
        raise ValueError(
            f"incomplete child set for {first.provision}: "
            f"found {actual_indices}, expected {expected_indices}"
        )
    comparable_fields = {
        "chunk_id",
        "chunk_index",
        "text",
        "defined_terms",
    }
    first_metadata = first.model_dump(exclude=comparable_fields)
    if any(
        record.model_dump(exclude=comparable_fields) != first_metadata
        for record in ordered[1:]
    ):
        raise ValueError(f"inconsistent child metadata for {first.provision}")
    defined_terms: list[str] = []
    seen_terms: set[str] = set()
    for record in ordered:
        for term in record.defined_terms:
            key = _normalize(term)
            if key not in seen_terms:
                defined_terms.append(term)
                seen_terms.add(key)
    return first.model_copy(
        update={
            "text": _join_child_text(ordered),
            "defined_terms": defined_terms,
            "chunk_index": 1,
            "chunk_count": declared_count,
        }
    )


class CorpusRepository:
    """Exact lookups over validated provision and PDF-alignment records."""

    def __init__(
        self,
        records: list[ProvisionRecord],
        alignments: list[PdfAlignment],
    ) -> None:
        self.records = sorted(records, key=lambda record: record.chunk_id)
        self._chunks: dict[str, ProvisionRecord] = {}
        for record in self.records:
            if record.chunk_id in self._chunks:
                raise ValueError(f"duplicate chunk ID: {record.chunk_id}")
            self._chunks[record.chunk_id] = record

        self._alignments: dict[str, PdfAlignment] = {}
        for alignment in sorted(alignments, key=lambda item: item.chunk_id):
            if alignment.chunk_id in self._alignments:
                raise ValueError(f"duplicate alignment ID: {alignment.chunk_id}")
            self._alignments[alignment.chunk_id] = alignment

        provisions: defaultdict[
            tuple[str, str], list[ProvisionRecord]
        ] = defaultdict(list)
        defined_terms: defaultdict[str, list[ProvisionRecord]] = defaultdict(list)
        for record in self.records:
            provisions[
                (_normalize(record.title_id), _normalize(record.provision))
            ].append(record)
            for term in {_normalize(item) for item in record.defined_terms}:
                defined_terms[term].append(record)
        self._provisions = {key: tuple(items) for key, items in provisions.items()}
        self._defined_terms = {
            key: tuple(items) for key, items in defined_terms.items()
        }
        self._sources = _project_sources(self.records)

    @classmethod
    def load(cls, records_path: Path, alignment_path: Path) -> CorpusRepository:
        """Load a repository from its two durable normalized artifacts."""

        if records_path.parent == alignment_path.parent:
            active_directory = records_path.parent.resolve(strict=True)
            records_path = active_directory / records_path.name
            alignment_path = active_directory / alignment_path.name
        records = load_records(records_path)
        alignments = load_alignments(alignment_path)
        _validate_artifact_pair(records, alignments)
        return cls(records, alignments)

    def get_chunk(self, chunk_id: str) -> ProvisionRecord | None:
        """Return an exact retrieval chunk by its deterministic ID."""

        return self._chunks.get(chunk_id)

    def alignment_for(self, chunk_id: str) -> PdfAlignment | None:
        """Return the authorised-PDF mapping for a chunk when available."""

        return self._alignments.get(chunk_id)

    def get_provision(
        self,
        title_id: str,
        provision: str,
        as_of: date | None,
    ) -> ProvisionRecord | None:
        """Return a complete exact provision applicable on an inclusive date."""

        candidates = self._provisions.get(
            (_normalize(title_id), _normalize(provision)), ()
        )
        applicable = [
            record
            for record in candidates
            if as_of is None or record.applies_on(as_of)
        ]
        return join_provision_children(applicable) if applicable else None

    def find_defined_term(
        self,
        term: str,
        title_id: str | None,
        as_of: date | None,
    ) -> list[ProvisionRecord]:
        """Return exact defined-term records, optionally scoped by title and date."""

        normalized_term = _normalize(term)
        normalized_title = _normalize(title_id) if title_id is not None else None
        return [
            record
            for record in self._defined_terms.get(normalized_term, ())
            if normalized_term in _normalize(record.text)
            and (normalized_title is None or _normalize(record.title_id) == normalized_title)
            and (as_of is None or record.applies_on(as_of))
        ]

    def list_sources(self) -> list[SourceVersion]:
        """List each register-volume source once in stable order."""

        return list(self._sources)


def _load_jsonl(path: Path, model: type[ModelT]) -> list[ModelT]:
    items: list[ModelT] = []
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                items.append(model.model_validate_json(line))
            except (ValidationError, ValueError) as exc:
                raise ValueError(f"malformed JSONL at {path}:{line_number}: {exc}") from exc
    return items


def _normalize(value: str) -> str:
    return value.strip().casefold()


def _join_child_text(children: Sequence[ProvisionRecord]) -> str:
    first_text = children[0].text.strip()
    parts = [first_text]
    first_lines = first_text.splitlines()
    shared_heading = first_lines[0].strip() if first_lines else ""
    for child in children[1:]:
        lines = child.text.strip().splitlines()
        if lines and lines[0].strip() == shared_heading:
            lines = lines[1:]
        child_text = "\n".join(lines).strip()
        if child_text:
            parts.append(child_text)
    return "\n\n".join(parts)


def _project_sources(records: Sequence[ProvisionRecord]) -> tuple[SourceVersion, ...]:
    sources: dict[tuple[str, int], SourceVersion] = {}
    for record in records:
        key = (_normalize(record.register_id), record.volume)
        if key in sources:
            continue
        if (
            record.source_docx is None
            or record.source_pdf is None
            or record.source_url is None
        ):
            raise ValueError(
                f"record {record.chunk_id} is missing source DOCX, PDF, or URL metadata"
            )
        sources[key] = SourceVersion(
            source_id=source_id_for(record.register_id, record.volume),
            title=record.title,
            title_id=record.title_id,
            register_id=record.register_id,
            compilation_number=record.compilation_number,
            compilation_date=record.compilation_date,
            effective_from=record.effective_from,
            effective_to=record.effective_to,
            volume=record.volume,
            contents=record.contents,
            source_docx=record.source_docx,
            source_pdf=record.source_pdf,
            source_url=record.source_url,
            unincorporated_amendment_register_ids=(
                record.unincorporated_amendment_register_ids
            ),
            instrument_kind=record.instrument_kind,
            amendment_status=record.amendment_status,
        )
    return tuple(sorted(sources.values(), key=lambda source: source.source_id))


def _validate_artifact_pair(
    records: Sequence[ProvisionRecord], alignments: Sequence[PdfAlignment]
) -> None:
    records_by_id = {record.chunk_id: record for record in records}
    alignments_by_id = {alignment.chunk_id: alignment for alignment in alignments}
    record_ids = set(records_by_id)
    alignment_ids = set(alignments_by_id)
    if record_ids != alignment_ids:
        missing = sorted(record_ids - alignment_ids)
        extra = sorted(alignment_ids - record_ids)
        raise ValueError(
            "alignment IDs do not match record IDs: "
            f"missing={missing[:3]!r}, extra={extra[:3]!r}"
        )
    for chunk_id, record in records_by_id.items():
        alignment = alignments_by_id[chunk_id]
        if alignment.source_pdf != record.source_pdf:
            raise ValueError(
                f"alignment PDF does not match record PDF for {chunk_id}: "
                f"{alignment.source_pdf!r} != {record.source_pdf!r}"
            )
