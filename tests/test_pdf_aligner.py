from pathlib import Path

import pymupdf

from customs_rag import pdf_aligner
from customs_rag.models import ProvisionRecord
from customs_rag.pdf_aligner import PdfAligner, normalize_pdf_text


def test_aligner_finds_operational_page_not_contents_duplicate(
    sample_pdf: Path, provision_record: ProvisionRecord
) -> None:
    alignment = PdfAligner().align(provision_record, sample_pdf)

    assert alignment.chunk_id == provision_record.chunk_id
    assert alignment.pdf_page_start == 2
    assert alignment.pdf_page_end == 2
    assert alignment.highlight_quote is not None
    assert "Collector may grant an authority" in alignment.highlight_quote
    assert alignment.alignment_confidence >= 0.8

    with pymupdf.open(sample_pdf) as document:
        selected_text = document[alignment.pdf_page_start - 1].get_text()
    assert normalize_pdf_text(alignment.highlight_quote) in normalize_pdf_text(
        selected_text
    )


def test_aligner_uses_body_excerpt_for_later_child(
    sample_pdf: Path, provision_record: ProvisionRecord
) -> None:
    child = ProvisionRecord.from_text(
        title=provision_record.title,
        title_id=provision_record.title_id,
        register_id=provision_record.register_id,
        volume=provision_record.volume,
        provision=provision_record.provision,
        heading=provision_record.heading,
        source_text="(2) The authority may be revoked by written notice.",
        effective_from=provision_record.effective_from,
        chunk_index=2,
        chunk_count=2,
    )

    alignment = PdfAligner().align(child, sample_pdf)

    assert alignment.pdf_page_start == 2
    assert alignment.highlight_quote is not None
    assert "revoked by written notice" in alignment.highlight_quote


def test_aligner_reuses_extracted_pages_for_same_volume(
    sample_pdf: Path, provision_record: ProvisionRecord, monkeypatch
) -> None:
    calls = 0
    real_extract = pdf_aligner.extract_pdf_pages

    def counted_extract(path: Path):
        nonlocal calls
        calls += 1
        return real_extract(path)

    monkeypatch.setattr(pdf_aligner, "extract_pdf_pages", counted_extract)
    aligner = PdfAligner()

    aligner.align(provision_record, sample_pdf)
    aligner.align(provision_record, sample_pdf)

    assert calls == 1


def test_aligner_returns_explicit_unmapped_record(
    blank_pdf: Path, provision_record: ProvisionRecord
) -> None:
    alignment = PdfAligner().align(provision_record, blank_pdf)

    assert alignment.pdf_page_start is None
    assert alignment.pdf_page_end is None
    assert alignment.highlight_quote is None
    assert alignment.alignment_confidence == 0


def test_aligner_prefers_opening_unit_for_first_child(
    multi_page_section_pdf: Path, provision_record: ProvisionRecord
) -> None:
    definitions = ProvisionRecord.from_text(
        title="Customs Regulation 2015",
        title_id="F2015L00375",
        register_id="F2026C00589",
        volume=1,
        provision="4",
        heading="Definitions",
        source_text=(
            "In this instrument:\n"
            "A much longer continuation definition appears on this later page "
            "and should not displace the opening page for the first child."
        ),
        effective_from=provision_record.effective_from,
    )

    alignment = PdfAligner().align(definitions, multi_page_section_pdf)

    assert alignment.pdf_page_start == 1
    assert alignment.highlight_quote == "In this instrument:"


def test_aligner_ranks_heading_only_above_excerpt_only_for_first_child(
    competing_matches_pdf: Path, provision_record: ProvisionRecord
) -> None:
    alignment = PdfAligner().align(provision_record, competing_matches_pdf)

    assert alignment.pdf_page_start == 2
    assert alignment.highlight_quote == "71AAAI Authority to deal"
    assert alignment.alignment_confidence >= 0.5


def test_official_split_child_stays_with_its_section(
    provision_record: ProvisionRecord,
) -> None:
    root = Path(__file__).resolve().parents[1]
    pdf_path = root / "corpus/raw/customs-act-1901/customs-act-1901-c191-vol-1.pdf"
    child = ProvisionRecord.from_text(
        title="Customs Act 1901",
        title_id="C1901A00006",
        register_id="C2026C00161",
        volume=1,
        provision="71C",
        heading=(
            "Authority to deal with goods in respect of which an import declaration "
            "has been made"
        ),
        source_text=(
            "(b) if the authority was given in respect of an electronic declaration—"
            "by sending electronically, to the person who made the declaration, a message "
            "stating that the authority is so suspended and setting out the reasons for "
            "the suspension."
        ),
        effective_from=provision_record.effective_from,
        chunk_index=2,
        chunk_count=2,
    )

    alignment = PdfAligner().align(child, pdf_path)

    assert alignment.pdf_page_start == 197
    assert alignment.highlight_quote is not None
    assert "authority is so suspended" in alignment.highlight_quote


def test_pdf_normalization_handles_register_artifacts() -> None:
    source = "self-assessed\u00a0clearance—authority\u00ad\nwith   goods"
    extracted = "self-\nassessed clearance-authority with goods"

    assert normalize_pdf_text(source) == normalize_pdf_text(extracted)


def test_pdf_normalization_treats_generated_table_pipes_as_spacing() -> None:
    assert normalize_pdf_text(
        "0101.21.00 | --Pure-bred breeding animals | Free"
    ) == normalize_pdf_text("0101.21.00 --Pure-bred breeding animals Free")
