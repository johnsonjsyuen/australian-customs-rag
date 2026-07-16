from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

import pytest

from customs_rag.index import (
    EffectiveDateScope,
    HybridStore,
    RankedChunk,
    SearchFilters,
    StaleIndexError,
)
from customs_rag.models import (
    IndexMetadata,
    PdfAlignment,
    ProvisionRecord,
    SearchHit,
    SearchResponse,
)
from customs_rag.repository import CorpusRepository
from customs_rag.service import RetrievalService


def make_record(**updates: Any) -> ProvisionRecord:
    values: dict[str, Any] = {
        "title": "Customs Act 1901",
        "title_id": "C1901A00006",
        "register_id": "C2026C00161",
        "compilation_number": "191",
        "compilation_date": date(2026, 3, 28),
        "effective_from": date(2026, 3, 28),
        "volume": 1,
        "source_docx": "corpus/raw/customs-act/volume-1.docx",
        "source_pdf": "corpus/raw/customs-act/volume-1.pdf",
        "source_url": "https://www.legislation.gov.au/C2026C00161",
        "instrument_kind": "act",
        "provision": "71AAAI",
        "heading": "Authority to deal",
        "source_text": "The Collector may grant an authority to deal with the goods.",
    }
    values.update(updates)
    return ProvisionRecord.from_text(**values)


def make_alignment(record: ProvisionRecord, page: int) -> PdfAlignment:
    assert record.source_pdf is not None
    return PdfAlignment(
        chunk_id=record.chunk_id,
        source_pdf=record.source_pdf,
        pdf_page_start=page,
        pdf_page_end=page,
        highlight_quote=record.heading,
        alignment_confidence=0.95,
    )


class FakeStore(HybridStore):
    def __init__(self, ranked: list[RankedChunk]) -> None:
        self.ranked = ranked
        self.search_calls: list[tuple[str, SearchFilters, int]] = []

    def build(self, records: Sequence[ProvisionRecord], metadata: IndexMetadata) -> None:
        raise AssertionError("service tests must not build an index")

    def search(self, query: str, filters: SearchFilters, limit: int) -> list[RankedChunk]:
        self.search_calls.append((query, filters, limit))
        return list(self.ranked)


def test_search_passes_filters_and_enriches_ranked_hits_in_store_order() -> None:
    lower_rank = make_record(
        provision="71AAA", heading="Movement application", source_text="Application body"
    )
    higher_rank = make_record()
    repository = CorpusRepository(
        [lower_rank, higher_rank],
        [make_alignment(lower_rank, 8), make_alignment(higher_rank, 2)],
    )
    store = FakeStore(
        [
            RankedChunk(chunk_id=higher_rank.chunk_id, score=0.91),
            RankedChunk(chunk_id=lower_rank.chunk_id, score=0.83),
        ]
    )
    service = RetrievalService(repository, store)

    response = service.search(
        "authority to deal",
        title_ids=[" c1901a00006 "],
        as_of=date(2026, 7, 1),
        top_k=2,
        operative_only=False,
    )

    assert store.search_calls == [
        (
            "authority to deal",
            SearchFilters(
                title_ids=["C1901A00006"],
                as_of=date(2026, 7, 1),
                operative_only=False,
            ),
            8,
        )
    ]
    assert [hit.record.chunk_id for hit in response.hits] == [
        higher_rank.chunk_id,
        lower_rank.chunk_id,
    ]
    assert [hit.score for hit in response.hits] == [0.91, 0.83]
    assert response.hits[0].alignment == make_alignment(higher_rank, 2)


@pytest.mark.parametrize("query", ["", "   ", "\n\t"])
def test_search_rejects_empty_queries_without_calling_store(query: str) -> None:
    store = FakeStore([])
    service = RetrievalService(CorpusRepository([], []), store)

    with pytest.raises(ValueError, match="query must not be empty"):
        service.search(query)

    assert store.search_calls == []


@pytest.mark.parametrize("top_k", [0, 26, -1])
def test_search_rejects_top_k_outside_the_public_limit(top_k: int) -> None:
    store = FakeStore([])
    service = RetrievalService(CorpusRepository([], []), store)

    with pytest.raises(ValueError, match="top_k must be between 1 and 25"):
        service.search("goods", top_k=top_k)

    assert store.search_calls == []


def test_search_reports_an_index_that_references_an_unknown_chunk() -> None:
    store = FakeStore([RankedChunk(chunk_id="missing", score=0.5)])
    service = RetrievalService(CorpusRepository([], []), store)

    with pytest.raises(StaleIndexError, match=r"unknown chunk ID.*missing"):
        service.search("goods")


def test_search_does_not_hide_store_staleness() -> None:
    class StaleStore(FakeStore):
        def search(self, query: str, filters: SearchFilters, limit: int) -> list[RankedChunk]:
            raise StaleIndexError("normalized checksum changed")

    service = RetrievalService(CorpusRepository([], []), StaleStore([]))

    with pytest.raises(StaleIndexError, match="normalized checksum changed"):
        service.search("goods")


def test_build_context_keeps_whole_ranked_records_within_the_cap() -> None:
    first = make_record(source_text="first complete legislative record")
    second = make_record(
        provision="71AAA", heading="Movement application", source_text="second record"
    )
    repository = CorpusRepository([first, second], [])
    first_hit = SearchHit(record=first, score=0.9)
    second_hit = SearchHit(record=second, score=0.8)
    first_response = SearchResponse(query="goods", hits=[first_hit], warnings=["warning"])
    uncapped = RetrievalService(repository, FakeStore([]), context_limit=100_000)
    first_context = uncapped.build_context(first_response)
    service = RetrievalService(
        repository,
        FakeStore([]),
        context_limit=len(first_context.rendered_context),
    )

    context = service.build_context(
        SearchResponse(
            query="goods",
            hits=[first_hit, second_hit],
            warnings=["warning"],
        )
    )

    assert context.rendered_context == first_context.rendered_context
    assert context.allowed_chunk_ids == {first.chunk_id}
    assert context.warnings == ["warning"]
    assert "second record" not in context.rendered_context


def test_exact_lookup_wrappers_return_pdf_enriched_hits() -> None:
    provision = make_record(defined_terms=["authority to deal"])
    alignment = make_alignment(provision, 2)
    service = RetrievalService(CorpusRepository([provision], [alignment]), FakeStore([]))

    exact = service.get_provision(" c1901a00006 ", " 71aaai ", as_of=date(2026, 3, 28))
    definitions = service.find_defined_term(
        " AUTHORITY TO DEAL ", title_id="C1901A00006", as_of=None
    )

    assert exact == SearchHit(record=provision, alignment=alignment, score=1.0)
    assert definitions == [SearchHit(record=provision, alignment=alignment, score=1.0)]
    assert service.get_provision("C1901A00006", "missing", None) is None


def make_tariff_repository(*, linked: bool = True) -> tuple[CorpusRepository, ProvisionRecord]:
    amendment_id = "C2026A00059"
    tariff = make_record(
        title="Customs Tariff Act 1995",
        title_id="C2004A04997",
        register_id="C2026C00158",
        compilation_number="98",
        compilation_date=date(2026, 3, 28),
        effective_from=date(2026, 4, 1),
        effective_to=date(2026, 6, 30),
        source_docx="corpus/raw/customs-tariff/volume-1.docx",
        source_pdf="corpus/raw/customs-tariff/volume-1.pdf",
        source_url="https://www.legislation.gov.au/C2026C00158",
        provision="19AABA",
        heading="Fuel duty",
        source_text="The rate of duty applies to relevant fuel.",
        unincorporated_amendment_register_ids=[amendment_id] if linked else [],
    )
    amendment = make_record(
        title="Treasury Laws Amendment (Fuel Excise Relief No. 2) Act 2026",
        title_id=amendment_id,
        register_id=amendment_id,
        compilation_number=None,
        compilation_date=None,
        effective_from=date(2026, 7, 1),
        effective_to=None,
        source_docx="corpus/raw/amendments/fuel-relief.docx",
        source_pdf="corpus/raw/amendments/fuel-relief.pdf",
        source_url=f"https://www.legislation.gov.au/{amendment_id}",
        instrument_kind="amending_act",
        amendment_status="unincorporated",
        provision="1",
        heading="Fuel tariff amendment",
        source_text="Amend the Customs Tariff Act 1995.",
    )
    return CorpusRepository([tariff, amendment], []), tariff


def test_tariff_warning_uses_ingested_relationship_and_commencement_data() -> None:
    repository, tariff = make_tariff_repository()
    store = FakeStore([RankedChunk(chunk_id=tariff.chunk_id, score=0.9)])
    service = RetrievalService(repository, store)

    response = service.search(
        "rate of duty for petrol",
        title_ids=["C2004A04997"],
        as_of=date(2026, 7, 1),
    )

    assert len(response.warnings) == 1
    assert "Customs Tariff Act 1995" in response.warnings[0]
    assert "C98" in response.warnings[0]
    assert "C2026A00059" in response.warnings[0]
    assert "2026-07-01" in response.warnings[0]
    assert store.search_calls[0][1].effective_date_scopes == (
        EffectiveDateScope(("C2004A04997",), date(2026, 6, 30)),
        EffectiveDateScope(("C2026A00059",), date(2026, 7, 1)),
    )


def test_unfiltered_post_commencement_search_conservatively_applies_tariff_overlay() -> None:
    repository, tariff = make_tariff_repository()
    store = FakeStore([RankedChunk(chunk_id=tariff.chunk_id, score=0.9)])
    service = RetrievalService(repository, store)

    response = service.search(
        "what duty applies to petrol?",
        as_of=date(2026, 7, 1),
    )

    assert any("C2026A00059" in warning for warning in response.warnings)
    assert store.search_calls[0][1].effective_date_scopes == (
        EffectiveDateScope(("C2004A04997",), date(2026, 6, 30)),
        EffectiveDateScope(("C2026A00059",), date(2026, 7, 1)),
    )


def test_post_commencement_exact_tariff_lookup_uses_c98_cutoff() -> None:
    repository, tariff = make_tariff_repository()
    service = RetrievalService(repository, FakeStore([]))

    hit = service.get_provision(
        tariff.title_id,
        tariff.provision,
        as_of=date(2026, 7, 1),
    )

    assert hit is not None
    assert hit.record.chunk_id == tariff.chunk_id


def test_tariff_warning_is_absent_before_commencement() -> None:
    repository, tariff = make_tariff_repository()
    service = RetrievalService(
        repository,
        FakeStore([RankedChunk(chunk_id=tariff.chunk_id, score=0.9)]),
    )
    before = service.search(
        "rate of duty",
        title_ids=["C2004A04997"],
        as_of=date(2026, 6, 30),
    )
    assert before.warnings == []


def test_tariff_query_fails_loudly_when_mandatory_relationship_is_missing() -> None:
    repository, tariff = make_tariff_repository(linked=False)
    service = RetrievalService(
        repository,
        FakeStore([RankedChunk(chunk_id=tariff.chunk_id, score=0.9)]),
    )

    with pytest.raises(StaleIndexError, match="C2026A00059"):
        service.search(
            "rate of duty",
            title_ids=["C2004A04997"],
            as_of=date(2026, 7, 1),
        )
