from customs_rag.docx_parser import DocxParser
from customs_rag.models import SourceVersion


def test_parser_preserves_legislative_structure(
    legislation_docx, source_version: SourceVersion
) -> None:
    records = DocxParser(max_chars=6_000).parse(legislation_docx, source_version)

    assert [record.provision for record in records[:2]] == ["1", "4"]
    assert "Contents entry" not in " ".join(record.text for record in records)
    assert records[1].part == "Part I—Introductory"
    assert records[1].division == "Division 1—General"
    assert records[1].defined_terms == [
        "Airport",
        "Collector",
        "Prohibited goods",
        "Carrier",
        "AHECC",
        "aircraft\u2019s stores",
        "ship\u2019s stores",
    ]


def test_parser_uses_itemhead_and_marks_endnotes_non_operative(
    legislation_docx, source_version: SourceVersion
) -> None:
    records = DocxParser().parse(legislation_docx, source_version)

    item = next(record for record in records if record.provision == "5")
    endnote = next(record for record in records if record.record_kind == "endnote")
    assert item.heading == "Application"
    assert "throughout Australia" in item.text
    assert endnote.provision == "endnote-1"
    assert not endnote.operative
    assert "information about this compilation" in endnote.text


def test_parser_qualifies_schedule_clauses_to_keep_ids_unique(
    legislation_docx, source_version: SourceVersion
) -> None:
    records = DocxParser().parse(legislation_docx, source_version)
    schedule_clause = next(
        record for record in records if record.heading == "First schedule clause"
    )

    assert schedule_clause.provision == "Schedule 1 clause 1"
    assert schedule_clause.chunk_id == "C1901A00006:schedule-1-clause-1:v1:c1"
    assert len({record.chunk_id for record in records}) == len(records)


def test_parser_qualifies_amending_schedule_items(
    amending_docx, amending_source: SourceVersion
) -> None:
    records = DocxParser().parse(amending_docx, amending_source)
    amendment = next(record for record in records if "Subsection 19AABA" in record.heading)

    assert amendment.provision == "Schedule 1 item 1"
    assert amendment.schedule == "Schedule 1—Amendments"
    assert amendment.part == "Customs Tariff Act 1995"
    assert len({record.chunk_id for record in records}) == len(records)


def test_parser_deduplicates_cells_exposed_by_word_merge(
    legislation_docx, source_version: SourceVersion
) -> None:
    records = DocxParser().parse(legislation_docx, source_version)
    interpretation = next(record for record in records if record.provision == "4")

    assert interpretation.text.count("Merged explanatory row") == 1
    assert "Tail text" in interpretation.text


def test_parser_does_not_treat_reference_codes_inside_provisions_as_tariff_items(
    legislation_docx, source_version: SourceVersion
) -> None:
    records = DocxParser().parse(legislation_docx, source_version)
    interpretation = next(record for record in records if record.provision == "4")

    assert not any(record.record_kind == "tariff_item" for record in records)
    assert "2207.20.10 | Reference code inside a provision | $100.00" in interpretation.text


def test_parser_splits_only_at_units_and_assigns_stable_child_ids(
    long_legislation_docx, source_version: SourceVersion
) -> None:
    path, paragraphs = long_legislation_docx
    parser = DocxParser(max_chars=150)

    first = parser.parse(path, source_version)
    second = parser.parse(path, source_version)

    assert len(first) == len(paragraphs)
    assert [record.chunk_id for record in first] == [
        "C1901A00006:99:v1:c1",
        "C1901A00006:99:v1:c2",
        "C1901A00006:99:v1:c3",
    ]
    assert [record.chunk_id for record in second] == [
        record.chunk_id for record in first
    ]
    assert all(record.chunk_count == 3 for record in first)
    for paragraph in paragraphs:
        assert sum(paragraph in record.text for record in first) == 1


def test_parser_preserves_content_directly_under_a_hierarchy_heading(
    hierarchy_only_docx, source_version: SourceVersion
) -> None:
    records = DocxParser().parse(hierarchy_only_docx, source_version)

    assert len(records) == 1
    assert records[0].provision == "Schedule I"
    assert records[0].heading == "Schedule I—The Commonwealth of Australia"
    assert "States and Territories" in records[0].text
    assert "Place | Australia" in records[0].text


def test_parser_keeps_hyphenated_hierarchy_record_ids_unique(
    hyphenated_hierarchy_docx, source_version: SourceVersion
) -> None:
    records = DocxParser().parse(hyphenated_hierarchy_docx, source_version)

    assert [record.provision for record in records] == ["Part 4-1", "Part 4-2"]
    assert [record.chunk_id for record in records] == [
        "C1901A00006:part-4-1:v1:c1",
        "C1901A00006:part-4-2:v1:c1",
    ]


def test_parser_qualifies_repeated_schedule_clauses_by_part(
    multipart_schedule_docx, source_version: SourceVersion
) -> None:
    records = DocxParser().parse(multipart_schedule_docx, source_version)

    assert [record.provision for record in records] == [
        "Schedule 13 Part 1 clause 1",
        "Schedule 13 Part 2 clause 1",
    ]
    assert len({record.chunk_id for record in records}) == len(records)


def test_parser_emits_tariff_item(
    tariff_docx, tariff_source: SourceVersion
) -> None:
    records = DocxParser(max_chars=6_000).parse(tariff_docx, tariff_source)

    item = next(record for record in records if record.provision == "0101.21.00")
    assert item.provision == "0101.21.00"
    assert item.heading == "Pure-bred breeding animals"
    assert item.chapter == "Chapter 1—Live animals"
    assert item.schedule == "Schedule 3—Tariff classifications"
    assert "Reference Number | Goods | Rate" in item.text
    assert "0101 | Live horses, asses, mules and hinnies" in item.text
    assert "0101.2 | Horses" in item.text
    assert "Pure-bred breeding animals" in item.text
    assert "Free" in item.text


def test_parser_preserves_operative_tariff_chapter_notes(
    tariff_docx, tariff_source: SourceVersion
) -> None:
    records = DocxParser().parse(tariff_docx, tariff_source)
    note = next(record for record in records if record.heading == "Notes.")

    assert note.provision == "Schedule 3 Chapter 1 Notes"
    assert note.operative
    assert "covers all live horses" in note.text


def test_parser_clears_chapter_when_a_new_tariff_section_starts(
    tariff_docx, tariff_source: SourceVersion
) -> None:
    records = DocxParser().parse(tariff_docx, tariff_source)
    section_note = next(
        record for record in records if "belong to the new section" in record.text
    )

    assert section_note.provision == "Schedule 3 Section II Notes"
    assert section_note.chapter is None
    assert len({record.chunk_id for record in records}) == len(records)


def test_parser_emits_qualified_items_from_non_classification_schedules(
    tariff_schedule_docx, tariff_schedule_source: SourceVersion
) -> None:
    records = DocxParser().parse(tariff_schedule_docx, tariff_schedule_source)
    items = [record for record in records if record.record_kind == "tariff_item"]

    assert [record.provision for record in items] == [
        "Schedule 4 item 1",
        "Schedule 4 item 1000",
    ]
    assert items[0].heading == "Scientific instruments prescribed by by-law"
    assert "Goods of a scientific kind" in items[0].text
    assert "Item | Description of goods | Rate of duty" in items[0].text
    assert "Free" in items[0].text
    assert "Scientific instruments" not in items[1].text


def test_parser_coalesces_schedule_notes_separated_by_tariff_tables(
    tariff_schedule_docx, tariff_schedule_source: SourceVersion
) -> None:
    records = DocxParser().parse(tariff_schedule_docx, tariff_schedule_source)
    schedule_records = [
        record for record in records if record.provision == "Schedule 4"
    ]

    assert len(schedule_records) == 1
    assert "See sections 15 and 18" in schedule_records[0].text
    assert "Scientific instruments is defined" in schedule_records[0].text
    assert len({record.chunk_id for record in records}) == len(records)
