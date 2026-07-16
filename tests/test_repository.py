from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from customs_rag.models import PdfAlignment, ProvisionRecord
from customs_rag.repository import CorpusRepository


def make_record(**updates: Any) -> ProvisionRecord:
    values: dict[str, Any] = {
        "title": "Customs Act 1901",
        "title_id": "C1901A00006",
        "register_id": "C2026C00161",
        "compilation_number": "191",
        "compilation_date": date(2026, 3, 28),
        "effective_from": date(2026, 3, 28),
        "effective_to": date(2026, 6, 30),
        "volume": 1,
        "contents": "sections 1-126C",
        "source_docx": "corpus/raw/customs-act-1901/volume-1.docx",
        "source_pdf": "corpus/raw/customs-act-1901/volume-1.pdf",
        "source_url": "https://www.legislation.gov.au/C1901A00006/latest/downloads",
        "instrument_kind": "act",
        "part": "Part V—Warehousing",
        "provision": "71AAAI",
        "heading": "Permission to move goods",
        "source_text": "first body",
    }
    values.update(updates)
    return ProvisionRecord.from_text(**values)


def make_alignment(chunk_id: str, page: int = 12) -> PdfAlignment:
    return PdfAlignment(
        chunk_id=chunk_id,
        source_pdf="corpus/raw/customs-act-1901/volume-1.pdf",
        pdf_page_start=page,
        pdf_page_end=page,
        highlight_quote="Permission to move goods",
        alignment_confidence=0.94,
    )


def write_jsonl(path: Path, items: list[ProvisionRecord | PdfAlignment]) -> None:
    path.write_text(
        "".join(json.dumps(item.model_dump(mode="json")) + "\n" for item in items),
        encoding="utf-8",
    )


def test_loads_jsonl_and_supports_direct_chunk_and_alignment_lookup(tmp_path: Path) -> None:
    record = make_record()
    alignment = make_alignment(record.chunk_id)
    records_path = tmp_path / "records.jsonl"
    alignments_path = tmp_path / "alignments.jsonl"
    write_jsonl(records_path, [record])
    write_jsonl(alignments_path, [alignment])

    repository = CorpusRepository.load(records_path, alignments_path)

    assert repository.get_chunk(record.chunk_id) == record
    assert repository.alignment_for(record.chunk_id) == alignment
    assert repository.get_chunk("missing") is None
    assert repository.alignment_for("missing") is None


def test_load_orders_records_deterministically(tmp_path: Path) -> None:
    later = make_record(provision="99", heading="Later", source_text="later")
    earlier = make_record(provision="1", heading="Earlier", source_text="earlier")
    records_path = tmp_path / "records.jsonl"
    alignments_path = tmp_path / "alignments.jsonl"
    write_jsonl(records_path, [later, earlier])
    write_jsonl(
        alignments_path,
        [make_alignment(later.chunk_id), make_alignment(earlier.chunk_id)],
    )

    repository = CorpusRepository.load(records_path, alignments_path)

    assert [record.chunk_id for record in repository.records] == sorted(
        [later.chunk_id, earlier.chunk_id]
    )


def test_rejects_duplicate_chunk_ids() -> None:
    record = make_record()

    with pytest.raises(ValueError, match=f"duplicate chunk ID: {record.chunk_id}"):
        CorpusRepository([record, record.model_copy()], [])


def test_rejects_duplicate_alignment_ids() -> None:
    record = make_record()
    alignment = make_alignment(record.chunk_id)

    with pytest.raises(ValueError, match=f"duplicate alignment ID: {record.chunk_id}"):
        CorpusRepository([record], [alignment, alignment.model_copy()])


@pytest.mark.parametrize(
    "bad_line",
    [
        "{not json}",
        json.dumps(
            {
                **make_record().model_dump(mode="json"),
                "volume": 0,
            }
        ),
    ],
    ids=["invalid-json", "invalid-record-schema"],
)
def test_reports_malformed_record_jsonl_with_the_line_number(
    tmp_path: Path, bad_line: str
) -> None:
    records_path = tmp_path / "records.jsonl"
    alignments_path = tmp_path / "alignments.jsonl"
    records_path.write_text(f"\n{bad_line}\n", encoding="utf-8")
    write_jsonl(alignments_path, [])

    with pytest.raises(ValueError, match=r"records\.jsonl:2"):
        CorpusRepository.load(records_path, alignments_path)


def test_reports_malformed_alignment_jsonl_with_the_line_number(tmp_path: Path) -> None:
    record = make_record()
    records_path = tmp_path / "records.jsonl"
    alignments_path = tmp_path / "alignments.jsonl"
    write_jsonl(records_path, [record])
    alignments_path.write_text(
        json.dumps(
            {
                **make_alignment(record.chunk_id).model_dump(mode="json"),
                "pdf_page_start": 0,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=r"alignments\.jsonl:1"):
        CorpusRepository.load(records_path, alignments_path)


def test_get_provision_rejoins_children_in_index_order_and_filters_inclusive_date() -> None:
    first = make_record(chunk_index=1, chunk_count=2, source_text="first body")
    second = make_record(chunk_index=2, chunk_count=2, source_text="second body")
    repository = CorpusRepository([second, first], [])

    record = repository.get_provision(
        " c1901a00006 ", " 71aaai ", date(2026, 3, 28)
    )

    assert record is not None
    assert record.chunk_index == 1
    assert record.chunk_count == 2
    assert record.text.index("first body") < record.text.index("second body")
    assert record.text.count("Customs Act 1901 — section 71AAAI") == 1
    assert (
        repository.get_provision("C1901A00006", "71AAAI", date(2026, 6, 30))
        is not None
    )
    assert (
        repository.get_provision("C1901A00006", "71AAAI", date(2026, 3, 27))
        is None
    )
    assert (
        repository.get_provision("C1901A00006", "71AAAI", date(2026, 7, 1))
        is None
    )


def test_get_provision_rejects_incomplete_child_set() -> None:
    first = make_record(chunk_index=1, chunk_count=3, source_text="first body")
    third = make_record(chunk_index=3, chunk_count=3, source_text="third body")
    repository = CorpusRepository([first, third], [])

    with pytest.raises(ValueError, match="incomplete child set"):
        repository.get_provision("C1901A00006", "71AAAI", None)


def test_load_rejects_missing_or_extra_alignment_ids(tmp_path: Path) -> None:
    record = make_record()
    extra = make_record(provision="72", heading="Other", source_text="other")
    records_path = tmp_path / "records.jsonl"
    alignments_path = tmp_path / "alignments.jsonl"
    write_jsonl(records_path, [record])
    write_jsonl(alignments_path, [make_alignment(extra.chunk_id)])

    with pytest.raises(ValueError, match="alignment IDs do not match"):
        CorpusRepository.load(records_path, alignments_path)


def test_load_rejects_alignment_for_wrong_pdf(tmp_path: Path) -> None:
    record = make_record()
    records_path = tmp_path / "records.jsonl"
    alignments_path = tmp_path / "alignments.jsonl"
    write_jsonl(records_path, [record])
    wrong = make_alignment(record.chunk_id).model_copy(
        update={"source_pdf": "corpus/raw/other.pdf"}
    )
    write_jsonl(alignments_path, [wrong])

    with pytest.raises(ValueError, match="PDF does not match"):
        CorpusRepository.load(records_path, alignments_path)


def test_find_defined_term_normalizes_filters_and_orders_results() -> None:
    later = make_record(
        provision="99",
        heading="Other definitions",
        source_text="Airport includes a landing place.",
        defined_terms=["Airport"],
    )
    earlier = make_record(
        provision="4",
        heading="Definitions",
        source_text="airport means an aerodrome.",
        defined_terms=["airport"],
    )
    other_title = make_record(
        title="Customs Regulation 2015",
        title_id="F2015L00375",
        register_id="F2026C00589",
        provision="5",
        heading="Definitions",
        source_text="airport has the same meaning.",
        defined_terms=["Airport"],
        instrument_kind="regulation",
    )
    repository = CorpusRepository([later, other_title, earlier], [])

    matches = repository.find_defined_term(
        " AIRPORT ", " c1901a00006 ", date(2026, 3, 28)
    )

    assert [record.provision for record in matches] == ["4", "99"]
    assert repository.find_defined_term(
        "airport", "C1901A00006", date(2026, 3, 27)
    ) == []
    assert len(repository.find_defined_term("airport", None, None)) == 3


def test_find_defined_term_ignores_child_metadata_without_term_text() -> None:
    definition = make_record(
        chunk_index=1,
        chunk_count=2,
        source_text="petrol includes benzine and gasoline.",
        defined_terms=["petrol", "warehouse licence"],
    )
    adjacent_child = make_record(
        chunk_index=2,
        chunk_count=2,
        source_text="warehouse licence has the meaning given by the Act.",
        defined_terms=["petrol", "warehouse licence"],
    )
    repository = CorpusRepository([adjacent_child, definition], [])

    matches = repository.find_defined_term(
        " PETROL ", " c1901a00006 ", date(2026, 3, 28)
    )

    assert [record.chunk_id for record in matches] == [definition.chunk_id]


def test_list_sources_deduplicates_register_volume_and_is_deterministic() -> None:
    same_volume = make_record(provision="99", heading="Later", source_text="later")
    volume_two = make_record(
        provision="126D",
        heading="Volume two",
        source_text="volume two body",
        volume=2,
        contents="sections 126D-183UAA",
        source_docx="corpus/raw/customs-act-1901/volume-2.docx",
        source_pdf="corpus/raw/customs-act-1901/volume-2.pdf",
    )
    regulation = make_record(
        title="Customs Regulation 2015",
        title_id="F2015L00375",
        register_id="F2026C00589",
        compilation_number="38",
        provision="5",
        heading="Definitions",
        source_text="regulation body",
        instrument_kind="regulation",
        source_docx="corpus/raw/customs-regulation-2015/customs-regulation.docx",
        source_pdf="corpus/raw/customs-regulation-2015/customs-regulation.pdf",
        source_url="https://www.legislation.gov.au/F2015L00375/latest/downloads",
        unincorporated_amendment_register_ids=["C2026A00059"],
    )
    repository = CorpusRepository([volume_two, regulation, same_volume, make_record()], [])

    sources = repository.list_sources()

    assert [source.source_id for source in sources] == [
        "c2026c00161-v1",
        "c2026c00161-v2",
        "f2026c00589-v1",
    ]
    assert [(source.register_id, source.volume) for source in sources] == [
        ("C2026C00161", 1),
        ("C2026C00161", 2),
        ("F2026C00589", 1),
    ]
    assert sources[1].contents == "sections 126D-183UAA"
    assert sources[2].unincorporated_amendment_register_ids == ["C2026A00059"]
