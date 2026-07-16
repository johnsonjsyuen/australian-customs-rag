from datetime import date
from pathlib import Path

import pymupdf
import pytest
from docx import Document
from docx.document import Document as DocumentObject
from docx.enum.style import WD_STYLE_TYPE

from customs_rag.models import ProvisionRecord, SourceVersion

LEGISLATION_PARAGRAPHS = [
    "(1) Alpha paragraph stays intact at a legislative paragraph boundary. "
    "It contains enough text to force deterministic chunking.",
    "(2) Beta paragraph stays intact at a legislative paragraph boundary. "
    "It also contains enough text to force deterministic chunking.",
    "(3) Gamma paragraph stays intact at a legislative paragraph boundary. "
    "It likewise contains enough text to force deterministic chunking.",
]


def _add_styles(document: DocumentObject, *names: str) -> None:
    existing = {style.name for style in document.styles}
    for name in names:
        if name not in existing:
            document.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)


@pytest.fixture
def source_version() -> SourceVersion:
    return SourceVersion(
        source_id="customs-act-1901-v1",
        title="Customs Act 1901",
        title_id="C1901A00006",
        register_id="C2026C00161",
        compilation_number="92",
        compilation_date=date(2026, 3, 28),
        effective_from=date(2026, 3, 28),
        volume=1,
        contents="sections 1 to 100",
        source_docx="corpus/raw/customs-act/C2026C00161-volume-1.docx",
        source_pdf="corpus/raw/customs-act/C2026C00161-volume-1.pdf",
        source_url="https://www.legislation.gov.au/C2026C00161",
        instrument_kind="act",
    )


@pytest.fixture
def tariff_source() -> SourceVersion:
    return SourceVersion(
        source_id="customs-tariff-act-1995-v3",
        title="Customs Tariff Act 1995",
        title_id="C2004A04997",
        register_id="C2026C00158",
        compilation_number="87",
        compilation_date=date(2026, 3, 28),
        effective_from=date(2026, 3, 28),
        volume=3,
        contents="Schedule 3",
        source_docx="corpus/raw/customs-tariff-act/C2026C00158-volume-3.docx",
        source_pdf="corpus/raw/customs-tariff-act/C2026C00158-volume-3.pdf",
        source_url="https://www.legislation.gov.au/C2026C00158",
        instrument_kind="act",
    )


@pytest.fixture
def legislation_docx(tmp_path: Path) -> Path:
    path = tmp_path / "customs-act.docx"
    document = Document()
    _add_styles(
        document,
        "LongT",
        "ActHead 1",
        "ActHead 2",
        "ActHead 3",
        "ActHead 5",
        "Definition",
        "ItemHead",
        "ENotesHeading 1",
        "ENotesHeading 2",
    )

    document.add_paragraph("Customs Act 1901", style="Title")
    document.add_paragraph("Contents")
    document.add_paragraph("Contents entry")
    document.add_paragraph("1 Short title ........................................ 1")
    document.add_paragraph("An Act relating to the Customs", style="LongT")
    document.add_paragraph("Part I—Introductory", style="ActHead 2")
    document.add_paragraph("1 Short title", style="ActHead 5")
    document.add_paragraph("This Act may be cited as the Customs Act 1901.")
    document.add_paragraph("Division 1—General", style="ActHead 3")
    document.add_paragraph("4 Interpretation", style="ActHead 5")
    document.add_paragraph(
        "Airport means a place appointed as an airport under section 15.",
        style="Definition",
    )
    document.add_paragraph(
        "Collector has the meaning given by section 8.", style="Definition"
    )
    document.add_paragraph(
        "Prohibited goods does not include tobacco.", style="Definition"
    )
    document.add_paragraph(
        "Carrier, in relation to goods, means the person carrying the goods.",
        style="Definition",
    )
    document.add_paragraph("AHECC: see Schedule 3.", style="Definition")
    document.add_paragraph(
        "aircraft\u2019s stores and ship\u2019s stores have the meanings given by section 130C.",
        style="Definition",
    )
    document.add_paragraph("(1) In this Act, expressions have their ordinary meaning.")

    table = document.add_table(rows=1, cols=3)
    row = table.rows[0]
    row.cells[0].text = "Merged explanatory row"
    row.cells[0].merge(row.cells[1])
    row.cells[2].text = "Tail text"
    code_row = table.add_row()
    code_row.cells[0].text = "2207.20.10"
    code_row.cells[1].text = "Reference code inside a provision"
    code_row.cells[2].text = "$100.00"

    document.add_paragraph("5 Application", style="ItemHead")
    document.add_paragraph("This section applies throughout Australia.")
    document.add_paragraph("Schedule 1—Supplementary rules", style="ActHead 1")
    document.add_paragraph("1 First schedule clause", style="ActHead 5")
    document.add_paragraph("This clause is distinct from section 1.")
    document.add_paragraph("Endnotes", style="ENotesHeading 1")
    document.add_paragraph("Endnote 1—About the endnotes", style="ENotesHeading 2")
    document.add_paragraph("The endnotes provide information about this compilation.")
    document.save(path)
    return path


@pytest.fixture
def long_legislation_docx(tmp_path: Path) -> tuple[Path, list[str]]:
    path = tmp_path / "long-customs-act.docx"
    document = Document()
    _add_styles(document, "LongT", "ActHead 5")
    document.add_paragraph("An Act relating to the Customs", style="LongT")
    document.add_paragraph("99 Long provision", style="ActHead 5")
    for paragraph in LEGISLATION_PARAGRAPHS:
        document.add_paragraph(paragraph)
    document.save(path)
    return path, LEGISLATION_PARAGRAPHS


@pytest.fixture
def hierarchy_only_docx(tmp_path: Path) -> Path:
    path = tmp_path / "hierarchy-only-schedule.docx"
    document = Document()
    _add_styles(document, "LongT", "ActHead 1", "subsection2")
    document.add_paragraph("An Act relating to the Customs", style="LongT")
    document.add_paragraph(
        "Schedule I—The Commonwealth of Australia", style="ActHead 1"
    )
    document.add_paragraph("The Commonwealth consists of the following places.")
    document.add_paragraph("(1) The States and Territories.", style="subsection2")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Place"
    table.rows[0].cells[1].text = "Australia"
    document.save(path)
    return path


@pytest.fixture
def hyphenated_hierarchy_docx(tmp_path: Path) -> Path:
    path = tmp_path / "hyphenated-hierarchy.docx"
    document = Document()
    _add_styles(document, "LongT", "ActHead 1")
    document.add_paragraph("An Act relating to taxation", style="LongT")
    document.add_paragraph(
        "Part 4-1—Special rules for entities", style="ActHead 1"
    )
    document.add_paragraph("Note: This Part contains entity rules.")
    document.add_paragraph(
        "Part 4-2—Special rules for supplies", style="ActHead 1"
    )
    document.add_paragraph("Note: This Part contains supply rules.")
    document.save(path)
    return path


@pytest.fixture
def multipart_schedule_docx(tmp_path: Path) -> Path:
    path = tmp_path / "multipart-schedule.docx"
    document = Document()
    _add_styles(document, "LongT", "ActHead 1", "ActHead 2", "ActHead 5")
    document.add_paragraph("An Act relating to imports", style="LongT")
    document.add_paragraph("Schedule 13—Import requirements", style="ActHead 1")
    document.add_paragraph("Part 1—Tests", style="ActHead 2")
    document.add_paragraph("1 Official purposes test", style="ActHead 5")
    document.add_paragraph("The first test applies.")
    document.add_paragraph("Part 2—Conditions", style="ActHead 2")
    document.add_paragraph("1 Official purposes condition", style="ActHead 5")
    document.add_paragraph("The first condition applies.")
    document.save(path)
    return path


@pytest.fixture
def tariff_docx(tmp_path: Path) -> Path:
    path = tmp_path / "customs-tariff.docx"
    document = Document()
    _add_styles(document, "LongT", "ActHead 2", "ActHead 3", "ActHead 5")
    document.add_paragraph("Customs Tariff Act 1995", style="Title")
    document.add_paragraph("Tariff contents entry")
    document.add_paragraph("An Act relating to duties of customs", style="LongT")
    document.add_paragraph("Schedule 3—Tariff classifications", style="ActHead 2")
    document.add_paragraph("Chapter 1—Live animals", style="ActHead 3")
    document.add_paragraph("Notes.", style="ActHead 5")
    document.add_paragraph("This Chapter covers all live horses unless excluded.")

    table = document.add_table(rows=4, cols=3)
    headers = ["Reference Number", "Goods", "Rate"]
    for cell, value in zip(table.rows[0].cells, headers, strict=True):
        cell.text = value
    rows = [
        ["0101", "Live horses, asses, mules and hinnies", ""],
        ["0101.2", "Horses", ""],
        ["0101.21.00", "Pure-bred breeding animals", "Free"],
    ]
    for row, values in zip(table.rows[1:], rows, strict=True):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value
    document.add_paragraph("Section II—Other goods", style="ActHead 2")
    document.add_paragraph("Notes.", style="ActHead 5")
    document.add_paragraph("These notes belong to the new section, not Chapter 1.")
    document.save(path)
    return path


@pytest.fixture
def tariff_schedule_source(tariff_source: SourceVersion) -> SourceVersion:
    return tariff_source.model_copy(
        update={
            "source_id": "customs-tariff-act-1995-v6",
            "volume": 6,
            "contents": "Schedules 4 to 16",
            "source_docx": "corpus/raw/customs-tariff-act/schedules.docx",
            "source_pdf": "corpus/raw/customs-tariff-act/schedules.pdf",
        }
    )


@pytest.fixture
def tariff_schedule_docx(tmp_path: Path) -> Path:
    path = tmp_path / "customs-tariff-schedules.docx"
    document = Document()
    _add_styles(document, "LongT", "ActHead 1")
    document.add_paragraph("An Act relating to duties of customs", style="LongT")
    document.add_paragraph("Schedule 4—Concessional rates of duty", style="ActHead 1")
    document.add_paragraph("Note: See sections 15 and 18.")

    table = document.add_table(rows=3, cols=3)
    table.rows[0].cells[0].text = "Goods of a scientific kind"
    table.rows[0].cells[0].merge(table.rows[0].cells[2])
    headers = ["Item", "Description of goods", "Rate of duty"]
    for cell, value in zip(table.rows[1].cells, headers, strict=True):
        cell.text = value
    for row, values in zip(
        table.rows[2:],
        [["1", "Scientific instruments prescribed by by-law", "Free"]],
        strict=True,
    ):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value

    document.add_paragraph("Note: Scientific instruments is defined in section 3.")
    later = document.add_table(rows=3, cols=3)
    later.rows[0].cells[0].text = "Other concessional goods"
    later.rows[0].cells[0].merge(later.rows[0].cells[2])
    for cell, value in zip(later.rows[1].cells, headers, strict=True):
        cell.text = value
    for row, values in zip(
        later.rows[2:],
        [["1000", "A later concessional item", "5%"]],
        strict=True,
    ):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value
    document.save(path)
    return path


@pytest.fixture
def amending_source() -> SourceVersion:
    return SourceVersion(
        source_id="fuel-excise-relief-2026",
        title="Treasury Laws Amendment (Fuel Excise Relief No. 2) Act 2026",
        title_id="C2026A00059",
        register_id="C2026A00059",
        effective_from=date(2026, 7, 1),
        volume=1,
        contents="Schedule 1 items 1 to 4",
        source_docx="corpus/raw/unincorporated-amendments/fuel-relief.docx",
        source_pdf="corpus/raw/unincorporated-amendments/fuel-relief.pdf",
        source_url="https://www.legislation.gov.au/C2026A00059",
        instrument_kind="amending_act",
        amendment_status="unincorporated",
    )


@pytest.fixture
def amending_docx(tmp_path: Path) -> Path:
    path = tmp_path / "amending-act.docx"
    document = Document()
    _add_styles(
        document,
        "LongT",
        "ActHead 5",
        "ActHead 6",
        "ActHead 9",
        "ItemHead",
        "Item",
    )
    document.add_paragraph("An Act to amend taxation law", style="LongT")
    document.add_paragraph("1 Short title", style="ActHead 5")
    document.add_paragraph("This Act has a short title.")
    document.add_paragraph("Schedule 1—Amendments", style="ActHead 6")
    document.add_paragraph("Customs Tariff Act 1995", style="ActHead 9")
    document.add_paragraph("1 Subsection 19AABA(1)", style="ItemHead")
    document.add_paragraph("Repeal the subsection and substitute new text.", style="Item")
    document.save(path)
    return path


@pytest.fixture
def provision_record() -> ProvisionRecord:
    return ProvisionRecord.from_text(
        title="Customs Act 1901",
        title_id="C1901A00006",
        register_id="C2026C00161",
        volume=1,
        provision="71AAAI",
        heading="Authority to deal",
        source_text=(
            "(1) The Collector may grant an authority to deal with the goods.\n"
            "(2) The authority may be revoked by written notice."
        ),
        effective_from=date(2026, 3, 28),
    )


@pytest.fixture
def sample_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "sample-authorised.pdf"
    document = pymupdf.open()
    contents = document.new_page()
    contents.insert_textbox(
        pymupdf.Rect(72, 120, 520, 300),
        "Contents\n71AAAI Authority to deal ........ 2",
        fontsize=11,
    )
    operative = document.new_page()
    operative.insert_textbox(
        pymupdf.Rect(72, 140, 520, 400),
        (
            "71AAAI Authority to deal\n"
            "(1) The Collector may grant an authority to deal with the goods.\n"
            "(2) The authority may be revoked by written notice."
        ),
        fontsize=11,
    )
    document.set_toc([[1, "71AAAI Authority to deal", 2]])
    document.save(path)
    document.close()
    return path


@pytest.fixture
def blank_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "blank.pdf"
    document = pymupdf.open()
    document.new_page()
    document.new_page()
    document.save(path)
    document.close()
    return path


@pytest.fixture
def multi_page_section_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "multi-page-section.pdf"
    document = pymupdf.open()
    opening = document.new_page()
    opening.insert_textbox(
        pymupdf.Rect(72, 140, 520, 300),
        "4 Definitions\nIn this instrument:",
        fontsize=11,
    )
    continuation = document.new_page()
    continuation.insert_textbox(
        pymupdf.Rect(72, 140, 520, 300),
        (
            "A much longer continuation definition appears on this later page "
            "and should not displace the opening page for the first child."
        ),
        fontsize=11,
    )
    document.set_toc([[1, "4 Definitions", 1]])
    document.save(path)
    document.close()
    return path


@pytest.fixture
def competing_matches_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "competing-matches.pdf"
    document = pymupdf.open()
    excerpt_only = document.new_page()
    excerpt_only.insert_textbox(
        pymupdf.Rect(72, 140, 520, 300),
        "(1) The Collector may grant an authority to deal with the goods.",
        fontsize=11,
    )
    heading_only = document.new_page()
    heading_only.insert_textbox(
        pymupdf.Rect(72, 140, 520, 300),
        "71AAAI Authority to deal",
        fontsize=11,
    )
    document.save(path)
    document.close()
    return path
