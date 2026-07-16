"""Stable data contracts shared by ingestion, retrieval, and web adapters."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

InstrumentKind = Literal["act", "regulation", "amending_act"]
RecordKind = Literal["provision", "tariff_item", "definition", "endnote"]
AmendmentStatus = Literal["incorporated", "unincorporated", "not_applicable"]
MAX_CITATION_QUOTE_CHARS = 500
NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
CitationQuoteStr = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=MAX_CITATION_QUOTE_CHARS,
    ),
]


def source_id_for(register_id: str, volume: int) -> str:
    """Return the stable identifier shared by ingestion, citations, and sources."""

    return f"{register_id.strip().casefold()}-v{volume}"


class ContractModel(BaseModel):
    """Fail fast when normalized artifacts drift from their declared schema."""

    model_config = ConfigDict(extra="forbid")


class ProvisionRecord(ContractModel):
    """One deterministic retrieval chunk from a legislative provision."""

    chunk_id: NonEmptyStr
    title: NonEmptyStr
    title_id: NonEmptyStr
    register_id: NonEmptyStr
    compilation_number: str | None = None
    compilation_date: date | None = None
    effective_from: date
    effective_to: date | None = None
    volume: int = Field(ge=1)
    contents: str | None = None
    source_docx: str | None = None
    source_pdf: str | None = None
    source_url: str | None = None
    unincorporated_amendment_register_ids: list[NonEmptyStr] = Field(
        default_factory=list
    )
    instrument_kind: InstrumentKind = "act"
    part: str | None = None
    division: str | None = None
    subdivision: str | None = None
    schedule: str | None = None
    chapter: str | None = None
    provision: NonEmptyStr
    heading: str
    parent_provision: str | None = None
    record_kind: RecordKind = "provision"
    defined_terms: list[str] = Field(default_factory=list)
    operative: bool = True
    amendment_status: AmendmentStatus = "not_applicable"
    text: NonEmptyStr
    chunk_index: int = Field(default=1, ge=1)
    chunk_count: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def validate_ranges(self) -> Self:
        if self.effective_to is not None and self.effective_to < self.effective_from:
            raise ValueError("effective_to must be on or after effective_from")
        if self.chunk_index > self.chunk_count:
            raise ValueError("chunk_index must not exceed chunk_count")
        return self

    def applies_on(self, as_of: date) -> bool:
        """Return whether this compilation applies on an inclusive date."""

        return self.effective_from <= as_of and (
            self.effective_to is None or as_of <= self.effective_to
        )

    @classmethod
    def from_text(
        cls,
        *,
        title: str,
        title_id: str,
        register_id: str,
        volume: int,
        provision: str,
        heading: str,
        source_text: str,
        effective_from: date,
        effective_to: date | None = None,
        compilation_number: str | None = None,
        compilation_date: date | None = None,
        contents: str | None = None,
        source_docx: str | None = None,
        source_pdf: str | None = None,
        source_url: str | None = None,
        unincorporated_amendment_register_ids: list[str] | None = None,
        instrument_kind: InstrumentKind = "act",
        part: str | None = None,
        division: str | None = None,
        subdivision: str | None = None,
        schedule: str | None = None,
        chapter: str | None = None,
        parent_provision: str | None = None,
        record_kind: RecordKind = "provision",
        defined_terms: list[str] | None = None,
        operative: bool = True,
        amendment_status: AmendmentStatus = "not_applicable",
        chunk_index: int = 1,
        chunk_count: int = 1,
    ) -> Self:
        normalized_title = title.strip()
        normalized_title_id = title_id.strip()
        normalized_register_id = register_id.strip()
        normalized_provision = provision.strip()
        provision_slug = re.sub(
            r"[^0-9a-z.]+", "-", normalized_provision.casefold()
        ).strip("-")
        if not provision_slug:
            provision_slug = "document"
        chunk_id = f"{normalized_title_id}:{provision_slug}:v{volume}:c{chunk_index}"
        label = cls._provision_label(instrument_kind, record_kind)
        prefix_parts = [f"{normalized_title} — {label} {normalized_provision}"]
        if heading:
            prefix_parts.append(heading)
        hierarchy = [part, division, subdivision, schedule, chapter]
        prefix_parts.extend(item for item in hierarchy if item)
        prefix = " — ".join(prefix_parts)
        text = f"{prefix}\n{source_text.strip()}" if source_text.strip() else prefix
        return cls(
            chunk_id=chunk_id,
            title=normalized_title,
            title_id=normalized_title_id,
            register_id=normalized_register_id,
            compilation_number=compilation_number,
            compilation_date=compilation_date,
            effective_from=effective_from,
            effective_to=effective_to,
            volume=volume,
            contents=contents,
            source_docx=source_docx,
            source_pdf=source_pdf,
            source_url=source_url,
            unincorporated_amendment_register_ids=list(
                unincorporated_amendment_register_ids or []
            ),
            instrument_kind=instrument_kind,
            part=part,
            division=division,
            subdivision=subdivision,
            schedule=schedule,
            chapter=chapter,
            provision=normalized_provision,
            heading=heading,
            parent_provision=parent_provision,
            record_kind=record_kind,
            defined_terms=list(defined_terms or []),
            operative=operative,
            amendment_status=amendment_status,
            text=text,
            chunk_index=chunk_index,
            chunk_count=chunk_count,
        )

    @staticmethod
    def _provision_label(instrument_kind: InstrumentKind, record_kind: RecordKind) -> str:
        if record_kind == "tariff_item":
            return "tariff item"
        if record_kind == "endnote":
            return "endnote"
        if instrument_kind == "regulation":
            return "regulation"
        if instrument_kind == "amending_act":
            return "item"
        return "section"


class PdfAlignment(ContractModel):
    """A sidecar mapping from one provision chunk to an authorised PDF."""

    chunk_id: NonEmptyStr
    source_pdf: NonEmptyStr
    pdf_page_start: int | None = Field(default=None, ge=1)
    pdf_page_end: int | None = Field(default=None, ge=1)
    highlight_quote: str | None = None
    alignment_confidence: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def validate_page_range(self) -> Self:
        if (
            self.pdf_page_start is not None
            and self.pdf_page_end is not None
            and self.pdf_page_end < self.pdf_page_start
        ):
            raise ValueError("pdf_page_end must be on or after pdf_page_start")
        return self


class SourceVersion(ContractModel):
    """Metadata for one downloaded legislative volume."""

    source_id: NonEmptyStr
    title: NonEmptyStr
    title_id: NonEmptyStr
    register_id: NonEmptyStr
    compilation_number: str | None = None
    compilation_date: date | None = None
    effective_from: date
    effective_to: date | None = None
    volume: int = Field(ge=1)
    contents: str | None = None
    source_docx: NonEmptyStr
    source_pdf: NonEmptyStr
    source_url: NonEmptyStr
    docx_url: str | None = None
    pdf_url: str | None = None
    unincorporated_amendment_register_ids: list[NonEmptyStr] = Field(
        default_factory=list
    )
    instrument_kind: InstrumentKind
    amendment_status: AmendmentStatus = "not_applicable"

    @model_validator(mode="after")
    def validate_effective_dates(self) -> Self:
        if self.effective_to is not None and self.effective_to < self.effective_from:
            raise ValueError("effective_to must be on or after effective_from")
        return self


class SearchHit(ContractModel):
    record: ProvisionRecord
    alignment: PdfAlignment | None = None
    score: float = Field(ge=0, allow_inf_nan=False)


class SearchResponse(ContractModel):
    query: str
    hits: list[SearchHit] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class IngestionWarning(ContractModel):
    code: NonEmptyStr
    message: NonEmptyStr
    source_path: str | None = None
    element_position: int | None = Field(default=None, ge=0)


class IngestionReport(ContractModel):
    source_count: int = Field(ge=0)
    record_count: int = Field(ge=0)
    alignment_count: int = Field(default=0, ge=0)
    warnings: list[IngestionWarning] = Field(default_factory=list)
    input_checksums: dict[str, str] = Field(default_factory=dict)


class IndexMetadata(ContractModel):
    collection: NonEmptyStr
    dense_model: NonEmptyStr
    sparse_model: NonEmptyStr
    corpus_checksum: NonEmptyStr
    record_count: int = Field(ge=0)
    built_at: datetime


class AnswerCitation(ContractModel):
    chunk_id: NonEmptyStr
    label: NonEmptyStr
    quote: CitationQuoteStr
    note: str | None = None


class EnrichedCitation(AnswerCitation):
    title: NonEmptyStr
    title_id: NonEmptyStr
    register_id: NonEmptyStr
    compilation_number: str | None = None
    effective_from: date
    effective_to: date | None = None
    source_id: NonEmptyStr
    source_pdf: NonEmptyStr
    pdf_page_start: int | None = Field(default=None, ge=1)
    pdf_page_end: int | None = Field(default=None, ge=1)
    highlight_quote: str | None = None

    @model_validator(mode="after")
    def validate_page_range(self) -> Self:
        if (
            self.pdf_page_start is not None
            and self.pdf_page_end is not None
            and self.pdf_page_end < self.pdf_page_start
        ):
            raise ValueError("pdf_page_end must be on or after pdf_page_start")
        return self


class StructuredAnswer(ContractModel):
    answer_markdown: str
    citations: list[AnswerCitation] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    cannot_answer: bool = False


class PromptContext(ContractModel):
    rendered_context: str
    research_date: date
    allowed_chunk_ids: set[str] = Field(default_factory=set)
    warnings: list[str] = Field(default_factory=list)
