"""Provision-aware parsing for Federal Register of Legislation DOCX files."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document
from docx.document import Document as DocumentObject
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph

from customs_rag.models import ProvisionRecord, RecordKind, SourceVersion

PROVISION_HEADING = re.compile(
    r"^(?P<id>[0-9]+[A-Z]*(?:\.[0-9A-Z]+)*)\s+(?P<title>.+)$"
)
TARIFF_CODE = re.compile(r"^[0-9]{4}(?:\.[0-9A-Z]{1,4}){0,3}$")
SCHEDULE_ITEM = re.compile(r"^[0-9]+[A-Z]*$")
ENDNOTE_HEADING = re.compile(
    r"^Endnote\s+(?P<id>[0-9]+)\s*[\u2013\u2014-]\s*(?P<title>.+)$",
    re.IGNORECASE,
)
DEFINITION_MARKER = re.compile(
    r"\b(?:does\s+not\s+include|means|includes|"
    r"has\s+(?:the\s+same\s+|the\s+)?meaning|have\s+the\s+meanings)\b|:",
    re.IGNORECASE,
)


@dataclass
class _Hierarchy:
    part: str | None = None
    division: str | None = None
    subdivision: str | None = None
    schedule: str | None = None
    chapter: str | None = None

    def copy(self) -> _Hierarchy:
        return _Hierarchy(
            part=self.part,
            division=self.division,
            subdivision=self.subdivision,
            schedule=self.schedule,
            chapter=self.chapter,
        )


@dataclass
class _PendingRecord:
    provision: str
    heading: str
    hierarchy: _Hierarchy
    record_kind: RecordKind = "provision"
    operative: bool = True
    units: list[str] = field(default_factory=list)
    defined_terms: list[str] = field(default_factory=list)
    deferred: bool = False


_StructuralKey = tuple[
    str,
    RecordKind,
    str | None,
    str | None,
    str | None,
    str | None,
    str | None,
]


def iter_body_content(document: DocumentObject) -> Iterator[Paragraph | Table]:
    """Yield paragraphs and tables in their original body order."""

    iterator = getattr(document, "iter_inner_content", None)
    if iterator is not None:
        yield from iterator()
        return

    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, document)
        elif isinstance(child, CT_Tbl):
            yield Table(child, document)


class DocxParser:
    """Convert legislation DOCX content into stable provision-sized records."""

    def __init__(self, max_chars: int = 6_000) -> None:
        if max_chars < 1:
            raise ValueError("max_chars must be positive")
        self.max_chars = max_chars

    def parse(self, path: Path, source: SourceVersion) -> list[ProvisionRecord]:
        document = Document(str(path))
        records: list[ProvisionRecord] = []
        hierarchy = _Hierarchy()
        pending: _PendingRecord | None = None
        deferred_structural: dict[_StructuralKey, _PendingRecord] = {}
        started = False
        in_endnotes = False

        def flush() -> None:
            nonlocal pending
            if pending is not None:
                if not pending.deferred:
                    records.extend(self._render(pending, source))
                pending = None

        def ensure_pending() -> _PendingRecord:
            nonlocal pending
            if pending is None:
                candidate = _orphan_record(hierarchy, source, in_endnotes)
                key = _structural_key(candidate)
                pending = deferred_structural.setdefault(key, candidate)
            return pending

        for element in iter_body_content(document):
            if isinstance(element, Paragraph):
                text = _clean_text(element.text)
                style = _style_key(element.style.name if element.style else "")
                if not text:
                    continue

                if not started:
                    if style == "longt":
                        started = True
                        continue
                    if not _is_legislative_style(style) or _looks_like_contents(text, style):
                        continue
                    started = True

                if style == "longt":
                    continue

                if style == "enotesheading1":
                    flush()
                    in_endnotes = True
                    hierarchy = _Hierarchy()
                    continue

                if style == "enotesheading2":
                    flush()
                    match = ENDNOTE_HEADING.fullmatch(text)
                    if match:
                        pending = _PendingRecord(
                            provision=f"endnote-{match.group('id')}",
                            heading=match.group("title"),
                            hierarchy=hierarchy.copy(),
                            record_kind="endnote",
                            operative=False,
                        )
                    continue

                if _is_hierarchy_style(style):
                    flush()
                    if text.casefold().startswith("endnotes"):
                        in_endnotes = True
                        hierarchy = _Hierarchy()
                    else:
                        hierarchy = _updated_hierarchy(hierarchy, text, style)
                    continue

                if style in {"acthead5", "itemhead"}:
                    match = PROVISION_HEADING.fullmatch(text)
                    if match:
                        flush()
                        provision = _qualified_provision(
                            match.group("id"), hierarchy, style
                        )
                        record_kind: RecordKind = "provision"
                        operative = True
                        if in_endnotes:
                            provision = f"endnote-{provision}"
                            record_kind = "endnote"
                            operative = False
                        pending = _PendingRecord(
                            provision=provision,
                            heading=match.group("title"),
                            hierarchy=hierarchy.copy(),
                            record_kind=record_kind,
                            operative=operative,
                        )
                    elif style == "acthead5":
                        flush()
                        pending = _PendingRecord(
                            provision=_structural_provision(text, hierarchy),
                            heading=text,
                            hierarchy=hierarchy.copy(),
                        )
                    else:
                        flush()
                        hierarchy = _updated_hierarchy(hierarchy, text, style)
                    continue

                current = ensure_pending()
                current.units.append(text)
                if style == "definition":
                    for term in _defined_terms(text):
                        if term not in current.defined_terms:
                            current.defined_terms.append(term)
                continue

            if not started:
                continue
            rows = [cells for cells in _table_rows(element) if cells]
            tariff_rows = [
                _tariff_row_identity(cells, hierarchy) for cells in rows
            ]
            is_tariff_table = (
                hierarchy.schedule is not None
                and "tariff" in source.title.casefold()
                and any(identity is not None for identity in tariff_rows)
            )
            if is_tariff_table:
                flush()
                table_headings: list[str] = []
                code_context: dict[int, str] = {}
                for cells, identity in zip(rows, tariff_rows, strict=True):
                    row_text = " | ".join(cells)
                    if identity is None:
                        if pending is None:
                            table_headings.append(row_text)
                        else:
                            pending.units.append(row_text)
                        continue
                    flush()
                    provision, depth, heading = identity
                    code_context = {
                        level: value
                        for level, value in code_context.items()
                        if level < depth
                    }
                    pending = _PendingRecord(
                        provision=provision,
                        heading=heading,
                        hierarchy=hierarchy.copy(),
                        record_kind="tariff_item",
                        units=[
                            *table_headings,
                            *(code_context[level] for level in sorted(code_context)),
                            row_text,
                        ],
                    )
                    code_context[depth] = row_text
                flush()
                continue

            for cells in rows:
                ensure_pending().units.append(" | ".join(cells))

        flush()
        for structural in deferred_structural.values():
            records.extend(self._render(structural, source))
        return records

    def _render(
        self, pending: _PendingRecord, source: SourceVersion
    ) -> list[ProvisionRecord]:
        chunks = self._split_units(pending.units)
        chunk_count = len(chunks)
        return [
            ProvisionRecord.from_text(
                title=source.title,
                title_id=source.title_id,
                register_id=source.register_id,
                compilation_number=source.compilation_number,
                compilation_date=source.compilation_date,
                effective_from=source.effective_from,
                effective_to=source.effective_to,
                volume=source.volume,
                contents=source.contents,
                source_docx=source.source_docx,
                source_pdf=source.source_pdf,
                source_url=source.source_url,
                unincorporated_amendment_register_ids=(
                    source.unincorporated_amendment_register_ids
                ),
                instrument_kind=source.instrument_kind,
                amendment_status=source.amendment_status,
                part=pending.hierarchy.part,
                division=pending.hierarchy.division,
                subdivision=pending.hierarchy.subdivision,
                schedule=pending.hierarchy.schedule,
                chapter=pending.hierarchy.chapter,
                provision=pending.provision,
                heading=pending.heading,
                source_text="\n".join(chunk),
                record_kind=pending.record_kind,
                defined_terms=pending.defined_terms,
                operative=pending.operative,
                chunk_index=index,
                chunk_count=chunk_count,
            )
            for index, chunk in enumerate(chunks, start=1)
        ]

    def _split_units(self, units: list[str]) -> list[list[str]]:
        if not units:
            return [[]]
        chunks: list[list[str]] = []
        current: list[str] = []
        current_chars = 0
        for unit in units:
            separator_chars = 1 if current else 0
            if current and current_chars + separator_chars + len(unit) > self.max_chars:
                chunks.append(current)
                current = []
                current_chars = 0
                separator_chars = 0
            current.append(unit)
            current_chars += separator_chars + len(unit)
        if current:
            chunks.append(current)
        return chunks


def _style_key(style_name: str) -> str:
    return re.sub(r"\s+", "", style_name).casefold()


def _clean_text(text: str) -> str:
    return re.sub(r"[\t\xa0 ]+", " ", text).strip()


def _is_legislative_style(style: str) -> bool:
    return style in {
        "longt",
        "acthead1",
        "acthead2",
        "acthead3",
        "acthead4",
        "acthead5",
        "acthead6",
        "acthead9",
        "itemhead",
        "enotesheading1",
        "enotesheading2",
    }


def _is_hierarchy_style(style: str) -> bool:
    return style in {
        "acthead1",
        "acthead2",
        "acthead3",
        "acthead4",
        "acthead6",
        "acthead9",
    }


def _looks_like_contents(text: str, style: str) -> bool:
    return style.startswith("toc") or bool(re.search(r"\.{3,}\s*[0-9]+$", text))


def _updated_hierarchy(current: _Hierarchy, text: str, style: str) -> _Hierarchy:
    updated = current.copy()
    folded = text.casefold()
    if folded.startswith("schedule"):
        return _Hierarchy(schedule=text)
    if folded.startswith("chapter"):
        updated.chapter = text
        updated.part = None
        updated.division = None
        updated.subdivision = None
        return updated
    if style == "acthead9":
        updated.part = text
        updated.division = None
        updated.subdivision = None
        updated.chapter = None
        return updated
    if folded.startswith("part") or style in {"acthead1", "acthead2"}:
        updated.part = text
        updated.division = None
        updated.subdivision = None
        updated.chapter = None
        return updated
    if folded.startswith("subdivision") or style == "acthead4":
        updated.subdivision = text
        return updated
    if folded.startswith("division") or style == "acthead3":
        updated.division = text
        updated.subdivision = None
        return updated
    return updated


def _defined_terms(text: str) -> list[str]:
    normalized = text.lstrip(" \t\u2018\u2019\u201c\u201d\"'")
    marker = DEFINITION_MARKER.search(normalized)
    if marker is None:
        return []
    prefix = normalized[: marker.start()].split(",", 1)[0]
    prefix = prefix.strip(" \t\u2018\u2019\u201c\u201d\"'.;:")
    if not prefix or len(prefix) > 120:
        return []
    if marker.group(0).casefold().startswith("have the meanings"):
        terms = re.split(r"\s+and\s+", prefix, flags=re.IGNORECASE)
    else:
        terms = [prefix]
    return [term.strip() for term in terms if term.strip()]


def _qualified_provision(raw_provision: str, hierarchy: _Hierarchy, style: str) -> str:
    if hierarchy.schedule is None:
        return raw_provision
    match = re.match(r"^Schedule\s+([0-9A-Z]+)\b", hierarchy.schedule, re.IGNORECASE)
    schedule = f"Schedule {match.group(1)}" if match else hierarchy.schedule.split("—", 1)[0]
    components = [schedule]
    if hierarchy.part and hierarchy.part.casefold().startswith("part"):
        components.append(_short_hierarchy_label(hierarchy.part, "Part"))
    unit = "item" if style == "itemhead" else "clause"
    components.extend((unit, raw_provision))
    return " ".join(components)


def _structural_provision(heading: str, hierarchy: _Hierarchy) -> str:
    components: list[str] = []
    if hierarchy.schedule:
        components.append(_short_hierarchy_label(hierarchy.schedule, "Schedule"))
    if hierarchy.chapter:
        components.append(_short_hierarchy_label(hierarchy.chapter, "Chapter"))
    elif hierarchy.part:
        components.append(_short_hierarchy_label(hierarchy.part, "Part"))
    components.append(heading.strip(" .:"))
    return " ".join(components)


def _orphan_record(
    hierarchy: _Hierarchy, source: SourceVersion, in_endnotes: bool
) -> _PendingRecord:
    if in_endnotes:
        return _PendingRecord(
            provision="endnotes-introduction",
            heading="Endnotes",
            hierarchy=hierarchy.copy(),
            record_kind="endnote",
            operative=False,
            deferred=True,
        )
    hierarchy_values = [
        (hierarchy.schedule, "Schedule"),
        (hierarchy.chapter, "Chapter"),
        (hierarchy.part, "Part"),
        (hierarchy.division, "Division"),
        (hierarchy.subdivision, "Subdivision"),
    ]
    components = [
        _short_hierarchy_label(value, kind)
        for value, kind in hierarchy_values
        if value is not None
    ]
    headings = [
        hierarchy.subdivision,
        hierarchy.division,
        hierarchy.chapter,
        hierarchy.part,
        hierarchy.schedule,
    ]
    heading = next((value for value in headings if value is not None), source.title)
    return _PendingRecord(
        provision=" ".join(components) if components else "document",
        heading=heading,
        hierarchy=hierarchy.copy(),
        deferred=True,
    )


def _structural_key(pending: _PendingRecord) -> _StructuralKey:
    hierarchy = pending.hierarchy
    return (
        pending.provision,
        pending.record_kind,
        hierarchy.part,
        hierarchy.division,
        hierarchy.subdivision,
        hierarchy.schedule,
        hierarchy.chapter,
    )


def _short_hierarchy_label(value: str, kind: str) -> str:
    match = re.match(
        rf"^{kind}\s+([0-9A-ZIVXLC]+(?:[.-][0-9A-ZIVXLC]+)*)\b",
        value,
        re.IGNORECASE,
    )
    return f"{kind} {match.group(1)}" if match else value.split("—", 1)[0]


def _tariff_heading(cells: list[str]) -> str:
    for value in cells[1:]:
        candidate = value.lstrip("-\u2013\u2014 ").strip()
        if re.search(r"[A-Za-z]", candidate) and candidate.casefold() != "free":
            return candidate
    return ""


def _tariff_row_identity(
    cells: list[str], hierarchy: _Hierarchy
) -> tuple[str, int, str] | None:
    if not cells or hierarchy.schedule is None:
        return None
    schedule_number = _schedule_number(hierarchy.schedule)
    if schedule_number == "3":
        if not TARIFF_CODE.fullmatch(cells[0]):
            return None
        return cells[0], cells[0].count("."), _tariff_heading(cells)
    if not SCHEDULE_ITEM.fullmatch(cells[0]):
        return None
    schedule = f"Schedule {schedule_number}" if schedule_number else "Schedule"
    heading = cells[1].splitlines()[0].strip()[:180] if len(cells) > 1 else ""
    return f"{schedule} item {cells[0]}", 0, heading


def _schedule_number(schedule: str) -> str | None:
    match = re.match(r"^Schedule\s+([0-9]+[A-Z]*)\b", schedule, re.IGNORECASE)
    return match.group(1).upper() if match else None


def _table_rows(table: Table) -> Iterator[list[str]]:
    for row in table.rows:
        seen_cells: set[int] = set()
        values: list[str] = []
        for cell in row.cells:
            cell_id = id(cell._tc)
            if cell_id in seen_cells:
                continue
            seen_cells.add(cell_id)
            value = _clean_text(cell.text)
            if value:
                values.append(value)
        yield values
