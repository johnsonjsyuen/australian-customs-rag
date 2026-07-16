from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from customs_rag import pdf_aligner
from customs_rag.repository import CorpusRepository
from customs_rag.settings import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.integration
def test_real_corpus_has_expected_law_versions_and_pdf_coverage() -> None:
    settings = Settings.from_root(PROJECT_ROOT)
    repository = CorpusRepository.load(
        settings.normalized_path,
        settings.alignment_path,
    )

    authority = repository.get_provision(
        "C1901A00006",
        "71AAAI",
        date(2026, 7, 16),
    )
    airport = repository.find_defined_term(
        "airport",
        "C1901A00006",
        date(2026, 7, 16),
    )
    petrol = repository.find_defined_term(
        "petrol",
        "F2015L00375",
        date(2026, 7, 16),
    )
    sources = repository.list_sources()
    operative = [record for record in repository.records if record.operative]
    mapped = [
        record
        for record in operative
        if (alignment := repository.alignment_for(record.chunk_id)) is not None
        and alignment.pdf_page_start is not None
    ]

    assert authority is not None
    assert airport
    assert [record.chunk_id for record in petrol] == ["F2015L00375:4:v1:c1"]
    assert "petrol includes:" in petrol[0].text.casefold()
    assert len(repository.records) == 22_685
    assert len(sources) == 55
    assert len({record.chunk_id for record in repository.records}) == len(repository.records)
    assert any(source.instrument_kind == "regulation" for source in sources)
    assert any(source.instrument_kind == "amending_act" for source in sources)
    assert any(record.record_kind == "tariff_item" for record in repository.records)
    assert any(
        source.register_id == "C2026A00059" and source.amendment_status == "unincorporated"
        for source in sources
    )
    assert any(
        source.title_id == "C2004A04997"
        and "C2026A00059" in source.unincorporated_amendment_register_ids
        for source in sources
    )
    assert len(mapped) / len(operative) >= 0.90

    for source in sources:
        pdf_path = settings.root / source.source_pdf
        assert pdf_path.is_file(), source.source_id
        assert pdf_path.read_bytes().startswith(b"%PDF"), source.source_id


@pytest.mark.integration
@pytest.mark.parametrize(
    ("chunk_id", "quote", "anchor_page", "answer_page"),
    [
        (
            "F2015L00375:4:v1:c1",
            "petrol includes: (a) benzine, benzol, gasoline, naphtha and pentane",
            12,
            14,
        ),
        (
            "C1901A00006:71aaai:v1:c1",
            (
                "(2) If the Department receives a self-assessed clearance declaration "
                "together with a cargo report, a Collector must communicate electronically"
            ),
            179,
            180,
        ),
    ],
)
def test_answer_quote_locator_refines_real_multi_page_provisions(
    chunk_id: str,
    quote: str,
    anchor_page: int,
    answer_page: int,
) -> None:
    settings = Settings.from_root(PROJECT_ROOT)
    repository = CorpusRepository.load(
        settings.normalized_path,
        settings.alignment_path,
    )
    record = repository.get_chunk(chunk_id)
    alignment = repository.alignment_for(chunk_id)
    assert record is not None
    assert alignment is not None
    assert alignment.pdf_page_start == anchor_page
    locator_type = getattr(pdf_aligner, "PdfQuoteLocator", None)
    assert locator_type is not None

    location = locator_type(settings.root).locate(record, alignment, quote)

    assert location is not None
    assert location.page_number == answer_page
