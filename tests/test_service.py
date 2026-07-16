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


def test_search_without_an_explicit_date_filters_to_today() -> None:
    fixed_today = date(2026, 7, 17)
    record = make_record()
    store = FakeStore([RankedChunk(chunk_id=record.chunk_id, score=0.9)])
    service = RetrievalService(
        CorpusRepository([record], []),
        store,
        today=lambda: fixed_today,
    )

    service.search("authority to deal")

    assert store.search_calls[0][1].as_of == fixed_today


def test_search_prepends_an_exact_provision_explicitly_named_in_the_question() -> None:
    exact = make_record(
        provision="71AAAB",
        heading="Passenger declarations",
        source_text="Duty and other import charges must be paid before authority is given.",
    )
    distractor = make_record(
        provision="71",
        heading="General authority",
        source_text="A Collector may give an authority to deal.",
    )
    store = FakeStore([RankedChunk(chunk_id=distractor.chunk_id, score=0.95)])
    service = RetrievalService(CorpusRepository([exact, distractor], []), store)

    response = service.search(
        "What payment is required under section 71AAAB?",
        as_of=date(2026, 7, 1),
    )

    assert [hit.record.chunk_id for hit in response.hits] == [
        exact.chunk_id,
        distractor.chunk_id,
    ]
    assert response.hits[0].score == 1.0


@pytest.mark.parametrize("kind", ["regulation", "subregulation", "reg", "rr", "r"])
def test_regulation_reference_adds_only_regulation_exact_hit_before_ranked_hits(
    kind: str,
) -> None:
    act = make_record(
        provision="28",
        heading="Power to require information",
        source_text="The Comptroller-General may require information.",
    )
    regulation = make_record(
        title="Customs Regulation 2015",
        title_id="F2015L00163",
        register_id="F2026C00077",
        source_docx="corpus/raw/customs-regulation/customs-regulation.docx",
        source_pdf="corpus/raw/customs-regulation/customs-regulation.pdf",
        source_url="https://www.legislation.gov.au/F2026C00077",
        instrument_kind="regulation",
        provision="28",
        heading="Information requirements",
        source_text="A notice must state the information required.",
    )
    store = FakeStore(
        [
            RankedChunk(chunk_id=act.chunk_id, score=0.91),
            RankedChunk(chunk_id=regulation.chunk_id, score=0.83),
        ]
    )
    service = RetrievalService(CorpusRepository([act, regulation], []), store)

    response = service.search(f"What does {kind} 28 require?", as_of=date(2026, 7, 1))

    assert [hit.record.chunk_id for hit in response.hits] == [
        regulation.chunk_id,
        act.chunk_id,
    ]
    assert [hit.score for hit in response.hits] == [1.0, 0.91]


@pytest.mark.parametrize("kind", ["section", "subsection", "s", "ss"])
def test_section_reference_adds_only_act_exact_hit_before_ranked_hits(kind: str) -> None:
    act = make_record(
        provision="28",
        heading="Power to require information",
        source_text="The Comptroller-General may require information.",
    )
    regulation = make_record(
        title="Customs Regulation 2015",
        title_id="F2015L00163",
        register_id="F2026C00077",
        source_docx="corpus/raw/customs-regulation/customs-regulation.docx",
        source_pdf="corpus/raw/customs-regulation/customs-regulation.pdf",
        source_url="https://www.legislation.gov.au/F2026C00077",
        instrument_kind="regulation",
        provision="28",
        heading="Information requirements",
        source_text="A notice must state the information required.",
    )
    store = FakeStore(
        [
            RankedChunk(chunk_id=regulation.chunk_id, score=0.91),
            RankedChunk(chunk_id=act.chunk_id, score=0.83),
        ]
    )
    service = RetrievalService(CorpusRepository([act, regulation], []), store)

    response = service.search(f"What does {kind} 28 require?", as_of=date(2026, 7, 1))

    assert [hit.record.chunk_id for hit in response.hits] == [
        act.chunk_id,
        regulation.chunk_id,
    ]
    assert [hit.score for hit in response.hits] == [1.0, 0.91]


def test_explicit_act_title_filter_does_not_override_regulation_reference_kind() -> None:
    act = make_record(
        provision="28",
        heading="Power to require information",
        source_text="The Comptroller-General may require information.",
    )
    service = RetrievalService(CorpusRepository([act], []), FakeStore([]))

    response = service.search(
        "What does regulation 28 require?",
        title_ids=[act.title_id],
        as_of=date(2026, 7, 1),
    )

    assert response.hits == []


def test_explicit_mixed_title_filter_intersects_regulation_reference_kind() -> None:
    act = make_record(
        provision="28",
        heading="Power to require information",
        source_text="The Comptroller-General may require information.",
    )
    regulation = make_record(
        title="Customs Regulation 2015",
        title_id="F2015L00163",
        register_id="F2026C00077",
        source_docx="corpus/raw/customs-regulation/customs-regulation.docx",
        source_pdf="corpus/raw/customs-regulation/customs-regulation.pdf",
        source_url="https://www.legislation.gov.au/F2026C00077",
        instrument_kind="regulation",
        provision="28",
        heading="Information requirements",
        source_text="A notice must state the information required.",
    )
    store = FakeStore(
        [
            RankedChunk(chunk_id=act.chunk_id, score=0.91),
            RankedChunk(chunk_id=regulation.chunk_id, score=0.83),
        ]
    )
    service = RetrievalService(CorpusRepository([act, regulation], []), store)

    response = service.search(
        "What does regulation 28 require?",
        title_ids=[act.title_id, regulation.title_id],
        as_of=date(2026, 7, 1),
    )

    assert [hit.record.chunk_id for hit in response.hits] == [
        regulation.chunk_id,
        act.chunk_id,
    ]
    assert [hit.score for hit in response.hits] == [1.0, 0.91]


def test_explicit_empty_title_filter_does_not_add_exact_reference_hits() -> None:
    act = make_record(
        provision="28",
        heading="Power to require information",
        source_text="The Comptroller-General may require information.",
    )
    service = RetrievalService(CorpusRepository([act], []), FakeStore([]))

    response = service.search(
        "What does section 28 require?",
        title_ids=[],
        as_of=date(2026, 7, 1),
    )

    assert response.hits == []


def test_item_reference_may_add_exact_hits_from_act_and_regulation_sources() -> None:
    act = make_record(
        provision="28",
        heading="Power to require information",
        source_text="The Comptroller-General may require information.",
    )
    regulation = make_record(
        title="Customs Regulation 2015",
        title_id="F2015L00163",
        register_id="F2026C00077",
        source_docx="corpus/raw/customs-regulation/customs-regulation.docx",
        source_pdf="corpus/raw/customs-regulation/customs-regulation.pdf",
        source_url="https://www.legislation.gov.au/F2026C00077",
        instrument_kind="regulation",
        provision="28",
        heading="Information requirements",
        source_text="A notice must state the information required.",
    )
    service = RetrievalService(CorpusRepository([act, regulation], []), FakeStore([]))

    response = service.search("What does item 28 require?", as_of=date(2026, 7, 1))

    assert [hit.record.chunk_id for hit in response.hits] == [
        act.chunk_id,
        regulation.chunk_id,
    ]


def test_multiple_reference_exact_hits_preserve_mention_order() -> None:
    act = make_record(
        provision="28",
        heading="Power to require information",
        source_text="The Comptroller-General may require information.",
    )
    regulation = make_record(
        title="Customs Regulation 2015",
        title_id="F2015L00163",
        register_id="F2026C00077",
        source_docx="corpus/raw/customs-regulation/customs-regulation.docx",
        source_pdf="corpus/raw/customs-regulation/customs-regulation.pdf",
        source_url="https://www.legislation.gov.au/F2026C00077",
        instrument_kind="regulation",
        provision="29",
        heading="Information requirements",
        source_text="A notice must state the information required.",
    )
    service = RetrievalService(CorpusRepository([act, regulation], []), FakeStore([]))

    response = service.search(
        "Compare regulation 29 with section 28 and r 29.",
        as_of=date(2026, 7, 1),
    )

    assert [hit.record.chunk_id for hit in response.hits] == [
        regulation.chunk_id,
        act.chunk_id,
    ]


def test_grouped_section_references_add_every_exact_hit_in_mention_order() -> None:
    section_28 = make_record(
        provision="28",
        heading="Power to require information",
        source_text="The Comptroller-General may require information.",
    )
    section_29 = make_record(
        provision="29",
        heading="Giving information",
        source_text="The information must be given in writing.",
    )
    service = RetrievalService(
        CorpusRepository([section_28, section_29], []),
        FakeStore([]),
    )

    response = service.search("Compare sections 28 and 29.", as_of=date(2026, 7, 1))

    assert [hit.record.chunk_id for hit in response.hits] == [
        section_28.chunk_id,
        section_29.chunk_id,
    ]


def test_grouped_ss_references_parse_comma_and_conjunction_tails() -> None:
    sections = [
        make_record(
            provision=provision,
            heading=f"Section {provision}",
            source_text=f"Text for section {provision}.",
        )
        for provision in ("71", "72", "73")
    ]
    service = RetrievalService(CorpusRepository(sections, []), FakeStore([]))

    response = service.search("Compare ss 71, 72 and 73.", as_of=date(2026, 7, 1))

    assert [hit.record.chunk_id for hit in response.hits] == [
        section.chunk_id for section in sections
    ]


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


def test_build_context_uses_the_injected_clock_when_date_is_omitted() -> None:
    fixed_today = date(2026, 7, 17)
    service = RetrievalService(
        CorpusRepository([], []),
        FakeStore([]),
        today=lambda: fixed_today,
    )

    context = service.build_context(SearchResponse(query="goods"))

    assert context.research_date == fixed_today


def test_build_context_preserves_an_explicit_research_date() -> None:
    service = RetrievalService(
        CorpusRepository([], []),
        FakeStore([]),
        today=lambda: date(1999, 1, 1),
    )

    context = service.build_context(
        SearchResponse(query="What applied in 2024?"),
        research_date=date(2026, 7, 1),
    )

    assert context.research_date == date(2026, 7, 1)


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


def test_build_context_keeps_ranked_prefix_after_oversized_nonmandatory_hit() -> None:
    first = make_record(source_text="first ranked record")
    oversized = make_record(
        provision="71AAA",
        heading="Oversized ranked record",
        source_text="oversized record " * 300,
    )
    smaller = make_record(
        provision="71AAB",
        heading="Smaller ranked record",
        source_text="smaller third record",
    )
    repository = CorpusRepository([first, oversized, smaller], [])
    first_hit = SearchHit(record=first, score=0.9)
    oversized_hit = SearchHit(record=oversized, score=0.8)
    smaller_hit = SearchHit(record=smaller, score=0.7)
    uncapped = RetrievalService(repository, FakeStore([]), context_limit=100_000)
    first_context = uncapped.build_context(
        SearchResponse(query="goods", hits=[first_hit])
    )
    first_and_smaller_context = uncapped.build_context(
        SearchResponse(query="goods", hits=[first_hit, smaller_hit])
    )
    service = RetrievalService(
        repository,
        FakeStore([]),
        context_limit=len(first_and_smaller_context.rendered_context),
    )

    context = service.build_context(
        SearchResponse(
            query="goods",
            hits=[first_hit, oversized_hit, smaller_hit],
        )
    )

    assert context.rendered_context == first_context.rendered_context
    assert context.allowed_chunk_ids == {first.chunk_id}
    assert smaller.chunk_id not in context.rendered_context


def test_build_context_reserves_space_for_mandatory_tariff_amendment_hit() -> None:
    repository, tariff = make_tariff_repository()
    amendment = next(
        record for record in repository.records if record.title_id == "C2026A00059"
    )
    large_tariff = tariff.model_copy(
        update={"text": f"{tariff.text}\n{'A large tariff record. ' * 300}"}
    )
    repository = CorpusRepository([large_tariff, amendment], [])
    store = FakeStore([RankedChunk(chunk_id=large_tariff.chunk_id, score=0.9)])
    uncapped = RetrievalService(repository, store, context_limit=100_000)
    response = uncapped.search(
        "tariff item for pure-bred breeding horses",
        as_of=date(2026, 7, 1),
    )
    amendment_hit = next(
        hit for hit in response.hits if hit.record.title_id == "C2026A00059"
    )
    mandatory_only = uncapped.build_context(
        SearchResponse(query=response.query, hits=[amendment_hit], warnings=response.warnings)
    )
    service = RetrievalService(
        repository,
        store,
        context_limit=len(mandatory_only.rendered_context),
    )

    context = service.build_context(response)

    assert context.allowed_chunk_ids == {amendment.chunk_id}
    assert amendment.chunk_id in context.rendered_context
    assert amendment.title_id in context.rendered_context
    assert amendment.text in context.rendered_context
    assert large_tariff.chunk_id not in context.rendered_context


def test_build_context_rejects_cap_smaller_than_mandatory_amendment_blocks() -> None:
    repository, _ = make_tariff_repository()
    amendment = next(
        record for record in repository.records if record.title_id == "C2026A00059"
    )
    response = SearchResponse(
        query="tariff item for horses",
        hits=[SearchHit(record=amendment, score=0.0)],
    )
    service = RetrievalService(repository, FakeStore([]), context_limit=1)

    with pytest.raises(
        ValueError,
        match=r"mandatory C2026A00059 Customs Tariff Act amendment context.*context_limit",
    ):
        service.build_context(response)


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


def test_exact_lookups_without_an_explicit_date_use_today(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed_today = date(2026, 4, 15)
    provision = make_record(defined_terms=["authority to deal"])
    repository = CorpusRepository([provision], [])
    provision_dates: list[date | None] = []
    definition_dates: list[date | None] = []
    original_get_provision = repository.get_provision
    original_find_defined_term = repository.find_defined_term

    def record_provision_date(
        title_id: str, provision_name: str, as_of: date | None
    ) -> ProvisionRecord | None:
        provision_dates.append(as_of)
        return original_get_provision(title_id, provision_name, as_of)

    def record_definition_date(
        term: str, title_id: str | None, as_of: date | None
    ) -> list[ProvisionRecord]:
        definition_dates.append(as_of)
        return original_find_defined_term(term, title_id, as_of)

    monkeypatch.setattr(repository, "get_provision", record_provision_date)
    monkeypatch.setattr(repository, "find_defined_term", record_definition_date)
    service = RetrievalService(repository, FakeStore([]), today=lambda: fixed_today)

    service.get_provision(provision.title_id, provision.provision)
    service.find_defined_term("authority to deal", provision.title_id)

    assert provision_dates == [fixed_today]
    assert definition_dates == [fixed_today]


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
        part="Customs Tariff Act 1995",
        provision="Schedule 1 item 1",
        heading="Subsection 19AABA(1)",
        source_text="Repeal subsection 19AABA(1) and substitute the new fuel duty rate.",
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


def test_unfiltered_post_commencement_search_omits_tariff_overlay_for_unrelated_hit() -> None:
    repository, tariff = make_tariff_repository()
    unrelated = make_record(
        provision="71AAAI",
        heading="Authority to deal",
        source_text="The Collector may grant an authority to deal with imported goods.",
    )
    repository = CorpusRepository([*repository.records, unrelated], [])
    store = FakeStore([RankedChunk(chunk_id=unrelated.chunk_id, score=0.9)])
    service = RetrievalService(repository, store)

    response = service.search(
        "when may the Collector grant an authority to deal?",
        as_of=date(2026, 7, 1),
    )

    assert response.warnings == []
    assert [hit.record.chunk_id for hit in response.hits] == [unrelated.chunk_id]
    assert store.search_calls[0][1].effective_date_scopes == (
        EffectiveDateScope((tariff.title_id,), date(2026, 6, 30)),
        EffectiveDateScope(("C2026A00059",), date(2026, 7, 1)),
    )


@pytest.mark.parametrize(
    "date_token",
    ["2026.07.01", "20260701", "01072026", "17072026"],
)
def test_unfiltered_post_commencement_date_token_does_not_activate_tariff_overlay(
    date_token: str,
) -> None:
    repository, _ = make_tariff_repository()
    unrelated = make_record(
        provision="71AAAI",
        heading="Authority to deal",
        source_text="The Collector may grant an authority to deal with imported goods.",
    )
    repository = CorpusRepository([*repository.records, unrelated], [])
    store = FakeStore([RankedChunk(chunk_id=unrelated.chunk_id, score=0.9)])
    service = RetrievalService(repository, store)

    response = service.search(
        f"What authority applied on {date_token}?",
        as_of=date(2026, 7, 1),
    )

    assert response.warnings == []
    assert [hit.record.chunk_id for hit in response.hits] == [unrelated.chunk_id]


@pytest.mark.parametrize(
    "query",
    [
        "Customs Tariff treatment for horses",
        "tariff item for horses",
        "tariff code for horses",
        "C98 treatment for horses",
        "classification 0101.21.00",
        "classification 01012100",
        "classification 2008.11.10",
        "tariff classification for horses",
        "tariff heading 0101",
        "what tariff applies?",
        "classification 01072026",
        "HS 17072026",
    ],
)
def test_tariff_identifying_query_activates_overlay_without_tariff_ranked_hit(
    query: str,
) -> None:
    repository, _ = make_tariff_repository()
    unrelated = make_record(
        provision="71AAAI",
        heading="Authority to deal",
        source_text="The Collector may grant an authority to deal with imported goods.",
    )
    repository = CorpusRepository([*repository.records, unrelated], [])
    store = FakeStore([RankedChunk(chunk_id=unrelated.chunk_id, score=0.9)])
    service = RetrievalService(repository, store)

    response = service.search(query, as_of=date(2026, 7, 1))

    assert any("C2026A00059" in warning for warning in response.warnings)
    assert any(hit.record.title_id == "C2026A00059" for hit in response.hits)


def test_unfiltered_post_commencement_search_dates_the_primary_scope() -> None:
    fixed_today = date(2026, 7, 10)
    repository, tariff = make_tariff_repository()
    store = FakeStore([RankedChunk(chunk_id=tariff.chunk_id, score=0.9)])
    service = RetrievalService(repository, store, today=lambda: fixed_today)

    service.search("what duty applies today?")

    assert store.search_calls[0][1].as_of == fixed_today


def test_tariff_transition_without_a_date_uses_injected_today() -> None:
    fixed_today = date(2026, 7, 10)
    repository, _ = make_tariff_repository()
    service = RetrievalService(
        repository,
        FakeStore([]),
        today=lambda: fixed_today,
    )

    transition = service._tariff_transition(None, None)

    assert transition is not None
    assert transition.effective_date_scopes[-1] == EffectiveDateScope(
        ("C2026A00059",),
        fixed_today,
    )


def test_post_commencement_search_always_supplies_customs_tariff_amendment_context() -> None:
    repository, tariff = make_tariff_repository()
    amendment = next(
        record for record in repository.records if record.title_id == "C2026A00059"
    )
    store = FakeStore([RankedChunk(chunk_id=tariff.chunk_id, score=0.9)])
    service = RetrievalService(repository, store)

    response = service.search(
        "tariff item for pure-bred breeding horses",
        as_of=date(2026, 7, 1),
    )
    context = service.build_context(response)

    assert [hit.record.chunk_id for hit in response.hits] == [
        tariff.chunk_id,
        amendment.chunk_id,
    ]
    assert amendment.chunk_id in context.allowed_chunk_ids
    assert amendment.text in context.rendered_context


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
