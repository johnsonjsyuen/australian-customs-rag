import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock

import pymupdf
import pytest

from customs_rag import pdf_aligner
from customs_rag.models import PdfAlignment, ProvisionRecord
from customs_rag.pdf_aligner import PdfAligner, PdfQuoteLocator, normalize_pdf_text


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


def test_quote_locator_finds_answer_quote_after_the_chunk_anchor(
    tmp_path: Path,
    multi_page_section_pdf: Path,
    provision_record: ProvisionRecord,
) -> None:
    quote = "A much longer continuation definition appears on this later page"
    record = _quote_record(
        provision_record,
        source_pdf=multi_page_section_pdf.name,
        source_text=f"In this instrument:\n{quote} and supports the answer.",
    )
    alignment = PdfAlignment(
        chunk_id=record.chunk_id,
        source_pdf=record.source_pdf or "",
        pdf_page_start=1,
        pdf_page_end=1,
        highlight_quote="In this instrument:",
        alignment_confidence=1,
    )
    location = PdfQuoteLocator(tmp_path).locate(record, alignment, quote)

    assert location is not None
    assert location.page_number == 2


def test_quote_locator_rejects_quote_absent_from_the_cited_chunk(
    tmp_path: Path,
    multi_page_section_pdf: Path,
    provision_record: ProvisionRecord,
) -> None:
    record = _quote_record(
        provision_record,
        source_pdf=multi_page_section_pdf.name,
        source_text="In this instrument:\nA supported definition.",
    )
    alignment = PdfAlignment(
        chunk_id=record.chunk_id,
        source_pdf=record.source_pdf or "",
        pdf_page_start=1,
        pdf_page_end=1,
        highlight_quote="In this instrument:",
        alignment_confidence=1,
    )
    with pytest.raises(ValueError, match="not present in cited chunk"):
        PdfQuoteLocator(tmp_path).locate(record, alignment, "unrelated PDF text")


def test_quote_locator_rejects_a_pdf_path_outside_the_repository_root(
    tmp_path: Path,
    provision_record: ProvisionRecord,
) -> None:
    root = tmp_path / "repository"
    root.mkdir()
    record = _quote_record(
        provision_record,
        source_pdf="../outside.pdf",
        source_text="The supported answer quote.",
    )
    alignment = PdfAlignment(
        chunk_id=record.chunk_id,
        source_pdf=record.source_pdf or "",
        pdf_page_start=1,
        pdf_page_end=1,
        highlight_quote="unrelated anchor",
        alignment_confidence=1,
    )
    with pytest.raises(ValueError, match="outside the repository root"):
        PdfQuoteLocator(root).locate(record, alignment, "supported answer quote")


def test_quote_locator_reuses_its_bounded_page_cache(
    tmp_path: Path,
    multi_page_section_pdf: Path,
    provision_record: ProvisionRecord,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    quote = "A much longer continuation definition appears on this later page"
    record = _quote_record(
        provision_record,
        source_pdf=multi_page_section_pdf.name,
        source_text=f"In this instrument:\n{quote}.",
    )
    alignment = PdfAlignment(
        chunk_id=record.chunk_id,
        source_pdf=record.source_pdf or "",
        pdf_page_start=1,
        pdf_page_end=1,
        highlight_quote="In this instrument:",
        alignment_confidence=1,
    )
    calls = 0
    real_extract = pdf_aligner.extract_pdf_pages

    def counted_extract(path: Path):
        nonlocal calls
        calls += 1
        return real_extract(path)

    monkeypatch.setattr(pdf_aligner, "extract_pdf_pages", counted_extract)
    locator = PdfQuoteLocator(tmp_path, cache_entries=2)

    assert locator.locate(record, alignment, quote) is not None
    assert locator.locate(record, alignment, quote) is not None
    assert calls == 1


def test_quote_locator_invalidates_same_size_replacement_with_restored_mtime(
    tmp_path: Path,
    multi_page_section_pdf: Path,
    provision_record: ProvisionRecord,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    quote = "A much longer continuation definition appears on this later page"
    record = _quote_record(
        provision_record,
        source_pdf=multi_page_section_pdf.name,
        source_text=f"In this instrument:\n{quote}.",
    )
    alignment = PdfAlignment(
        chunk_id=record.chunk_id,
        source_pdf=record.source_pdf or "",
        pdf_page_start=1,
        pdf_page_end=1,
        highlight_quote="In this instrument:",
        alignment_confidence=1,
    )
    calls = 0
    real_extract = pdf_aligner.extract_pdf_pages

    def counted_extract(path: Path):
        nonlocal calls
        calls += 1
        return real_extract(path)

    monkeypatch.setattr(pdf_aligner, "extract_pdf_pages", counted_extract)
    locator = PdfQuoteLocator(tmp_path)
    assert locator.locate(record, alignment, quote) is not None

    contents = multi_page_section_pdf.read_bytes()
    original = multi_page_section_pdf.stat()
    replacement = tmp_path / "replacement.pdf"
    replacement.write_bytes(contents)
    os.utime(
        replacement,
        ns=(original.st_atime_ns, original.st_mtime_ns),
    )
    os.replace(replacement, multi_page_section_pdf)
    os.utime(
        multi_page_section_pdf,
        ns=(original.st_atime_ns, original.st_mtime_ns),
    )
    replaced = multi_page_section_pdf.stat()
    assert replaced.st_size == original.st_size
    assert replaced.st_mtime_ns == original.st_mtime_ns
    assert replaced.st_ino != original.st_ino

    assert locator.locate(record, alignment, quote) is not None
    assert calls == 2


def test_quote_locator_extracts_different_pdfs_concurrently(
    tmp_path: Path,
    multi_page_section_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_pdf = multi_page_section_pdf.resolve()
    second_pdf = (tmp_path / "second.pdf").resolve()
    second_pdf.write_bytes(first_pdf.read_bytes())
    first_extract_started = Event()
    second_extract_started = Event()
    release_first_extract = Event()
    real_extract = pdf_aligner.extract_pdf_pages

    def blocking_extract(path: Path):
        resolved = path.resolve()
        if resolved == first_pdf:
            first_extract_started.set()
            assert release_first_extract.wait(timeout=5)
        elif resolved == second_pdf:
            second_extract_started.set()
        return real_extract(path)

    monkeypatch.setattr(pdf_aligner, "extract_pdf_pages", blocking_extract)
    locator = PdfQuoteLocator(tmp_path, cache_entries=2)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(locator._extraction_for, first_pdf)
        assert first_extract_started.wait(timeout=5)
        second = executor.submit(locator._extraction_for, second_pdf)
        try:
            assert second_extract_started.wait(timeout=1), (
                "extracting one PDF blocked extraction of a different PDF"
            )
        finally:
            release_first_extract.set()
        first.result(timeout=5)
        second.result(timeout=5)


def test_quote_locator_single_flights_concurrent_cold_lookup_for_one_pdf(
    tmp_path: Path,
    multi_page_section_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdf_path = multi_page_section_pdf.resolve()
    first_extract_started = Event()
    second_lookup_started = Event()
    release_first_extract = Event()
    calls_lock = Lock()
    calls = 0
    real_extract = pdf_aligner.extract_pdf_pages

    def blocking_extract(path: Path):
        nonlocal calls
        with calls_lock:
            calls += 1
            call_number = calls
        if call_number == 1:
            first_extract_started.set()
            assert release_first_extract.wait(timeout=5)
        return real_extract(path)

    def second_lookup():
        second_lookup_started.set()
        return locator._extraction_for(pdf_path)

    monkeypatch.setattr(pdf_aligner, "extract_pdf_pages", blocking_extract)
    locator = PdfQuoteLocator(tmp_path)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(locator._extraction_for, pdf_path)
        assert first_extract_started.wait(timeout=5)
        second = executor.submit(second_lookup)
        assert second_lookup_started.wait(timeout=5)
        release_first_extract.set()
        first.result(timeout=5)
        second.result(timeout=5)

    assert calls == 1


def test_quote_locator_does_not_claim_an_equally_near_ambiguous_page(
    tmp_path: Path,
    provision_record: ProvisionRecord,
) -> None:
    pdf_path = tmp_path / "ambiguous.pdf"
    quote = "A repeated answer passage with enough distinguishing words."
    document = pymupdf.open()
    document.new_page().insert_text((72, 100), quote)
    document.new_page().insert_text((72, 100), "4 Definitions")
    document.new_page().insert_text((72, 100), quote)
    document.save(pdf_path)
    document.close()
    record = _quote_record(
        provision_record,
        source_pdf=pdf_path.name,
        source_text=quote,
    )
    alignment = PdfAlignment(
        chunk_id=record.chunk_id,
        source_pdf=record.source_pdf or "",
        pdf_page_start=2,
        pdf_page_end=2,
        highlight_quote="4 Definitions",
        alignment_confidence=1,
    )
    assert PdfQuoteLocator(tmp_path).locate(record, alignment, quote) is None


def test_quote_locator_prefers_unique_cited_record_context_over_a_nearer_duplicate(
    tmp_path: Path,
    provision_record: ProvisionRecord,
) -> None:
    pdf_path = tmp_path / "misleading-near-duplicate.pdf"
    quote = "The repeated answer passage applies to these goods."
    lead_in = "Distinctive cited provision lead-in for the regulated consignment."
    consequence = "Distinctive cited consequence requires electronic notification."
    document = pymupdf.open()
    correct = document.new_page()
    correct.insert_textbox(
        pymupdf.Rect(72, 100, 520, 300),
        f"4 Definitions\n{lead_in}\n{quote}\n{consequence}",
        fontsize=11,
    )
    document.new_page().insert_text((72, 100), "Unrelated intervening provision")
    wrong = document.new_page()
    wrong.insert_textbox(
        pymupdf.Rect(72, 100, 520, 250),
        f"99 Other provision\n{quote}\nAn unrelated statutory consequence.",
        fontsize=11,
    )
    document.save(pdf_path)
    document.close()
    record = _quote_record(
        provision_record,
        source_pdf=pdf_path.name,
        source_text=f"{lead_in}\n{quote}\n{consequence}",
    )
    stale_alignment = PdfAlignment(
        chunk_id=record.chunk_id,
        source_pdf=record.source_pdf or "",
        pdf_page_start=3,
        pdf_page_end=3,
        highlight_quote=quote,
        alignment_confidence=0.99,
    )

    location = PdfQuoteLocator(tmp_path).locate(record, stale_alignment, quote)

    assert location is not None
    assert location.page_number == 1


def _quote_record(
    template: ProvisionRecord,
    *,
    source_pdf: str,
    source_text: str,
) -> ProvisionRecord:
    return ProvisionRecord.from_text(
        title="Customs Regulation 2015",
        title_id="F2015L00375",
        register_id="F2026C00589",
        volume=1,
        provision="4",
        heading="Definitions",
        source_text=source_text,
        source_pdf=source_pdf,
        effective_from=template.effective_from,
    )
