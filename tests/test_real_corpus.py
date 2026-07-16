from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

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
    assert len(repository.records) == 16_673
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
