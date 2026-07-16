"""Validated retrieval rules shared by the web, CLI, and MCP adapters."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from customs_rag.index import (
    EffectiveDateScope,
    HybridStore,
    RankedChunk,
    SearchFilters,
    StaleIndexError,
)
from customs_rag.models import (
    PromptContext,
    SearchHit,
    SearchResponse,
    SourceVersion,
)
from customs_rag.repository import CorpusRepository

DEFAULT_CONTEXT_LIMIT = 40_000
MAX_TOP_K = 25
DEFAULT_TOP_K = 8
TARIFF_COMPILATION = "C98"
TARIFF_AMENDMENT_REGISTER_ID = "C2026A00059"
TARIFF_AMENDMENT_COMMENCEMENT = date(2026, 7, 1)
TARIFF_COMPILATION_CUTOFF = TARIFF_AMENDMENT_COMMENCEMENT - timedelta(days=1)


@dataclass(frozen=True)
class _TariffTransition:
    tariff_title_ids: tuple[str, ...]
    effective_date_scopes: tuple[EffectiveDateScope, ...]
    warning: str


class RetrievalService:
    """Coordinate hybrid ranking, exact lookup, context, and currency warnings."""

    def __init__(
        self,
        repository: CorpusRepository,
        store: HybridStore,
        *,
        context_limit: int = DEFAULT_CONTEXT_LIMIT,
    ) -> None:
        self.repository = repository
        self.store = store
        self.context_limit = context_limit

    def search(
        self,
        query: str,
        title_ids: list[str] | None = None,
        as_of: date | None = None,
        top_k: int = DEFAULT_TOP_K,
        operative_only: bool = True,
    ) -> SearchResponse:
        """Return validated and PDF-enriched hybrid search results."""

        if not query.strip():
            raise ValueError("query must not be empty")
        if not 1 <= top_k <= MAX_TOP_K:
            raise ValueError("top_k must be between 1 and 25")
        normalized_title_ids = _normalize_title_ids(title_ids)
        tariff_transition = self._tariff_transition(normalized_title_ids, as_of)
        filters = SearchFilters(
            title_ids=normalized_title_ids,
            as_of=as_of,
            operative_only=operative_only,
            effective_date_scopes=(
                tariff_transition.effective_date_scopes if tariff_transition else ()
            ),
        )
        ranked = self.store.search(query, filters, limit=min(100, top_k * 4))
        hits = [self._enrich(item) for item in ranked[:top_k]]
        warnings = [tariff_transition.warning] if tariff_transition else []
        return SearchResponse(query=query, hits=hits, warnings=warnings)

    def get_provision(
        self,
        title_id: str,
        provision: str,
        as_of: date | None = None,
    ) -> SearchHit | None:
        """Return an exact complete provision with its first-child PDF mapping."""

        normalized_title = title_id.strip().upper()
        transition = self._tariff_transition([normalized_title], as_of)
        lookup_date = as_of
        if transition and normalized_title in transition.tariff_title_ids:
            lookup_date = TARIFF_COMPILATION_CUTOFF
        record = self.repository.get_provision(title_id, provision, lookup_date)
        if record is None:
            return None
        return SearchHit(
            record=record,
            alignment=self.repository.alignment_for(record.chunk_id),
            score=1.0,
        )

    def find_defined_term(
        self,
        term: str,
        title_id: str | None = None,
        as_of: date | None = None,
    ) -> list[SearchHit]:
        """Return exact defined-term chunks enriched with PDF mappings."""

        normalized_title = title_id.strip().upper() if title_id is not None else None
        transition = self._tariff_transition(
            [normalized_title] if normalized_title is not None else None,
            as_of,
        )
        records = self.repository.find_defined_term(term, title_id, as_of)
        if transition and (
            normalized_title is None or normalized_title in transition.tariff_title_ids
        ):
            for tariff_title_id in transition.tariff_title_ids:
                records.extend(
                    self.repository.find_defined_term(
                        term,
                        tariff_title_id,
                        TARIFF_COMPILATION_CUTOFF,
                    )
                )
        records = list({record.chunk_id: record for record in records}.values())
        return [
            SearchHit(
                record=record,
                alignment=self.repository.alignment_for(record.chunk_id),
                score=1.0,
            )
            for record in records
        ]

    def build_context(self, response: SearchResponse) -> PromptContext:
        """Render complete ranked records without crossing the configured cap."""

        blocks: list[str] = []
        allowed_chunk_ids: set[str] = set()
        rendered_length = 0
        for hit in response.hits:
            block = _render_hit(hit)
            separator = "\n\n" if blocks else ""
            addition_length = len(separator) + len(block)
            if rendered_length + addition_length > self.context_limit:
                break
            blocks.append(block)
            allowed_chunk_ids.add(hit.record.chunk_id)
            rendered_length += addition_length
        return PromptContext(
            rendered_context="\n\n".join(blocks),
            allowed_chunk_ids=allowed_chunk_ids,
            warnings=response.warnings,
        )

    def _enrich(self, ranked: RankedChunk) -> SearchHit:
        record = self.repository.get_chunk(ranked.chunk_id)
        if record is None:
            raise StaleIndexError(
                f"search index returned unknown chunk ID {ranked.chunk_id!r}; rebuild the index"
            )
        return SearchHit(
            record=record,
            alignment=self.repository.alignment_for(record.chunk_id),
            score=ranked.score,
        )

    def _tariff_transition(
        self,
        title_ids: list[str] | None,
        as_of: date | None,
    ) -> _TariffTransition | None:
        sources = self.repository.list_sources()
        tariff_sources = [source for source in sources if _is_customs_tariff(source)]
        if not tariff_sources:
            return None

        research_date = as_of or date.today()
        if research_date < TARIFF_AMENDMENT_COMMENCEMENT:
            return None
        c98_sources = [
            source
            for source in tariff_sources
            if _compilation_label(source.compilation_number) == TARIFF_COMPILATION
        ]
        tariff_title_ids = tuple(
            sorted({source.title_id.strip().upper() for source in c98_sources})
        )
        requested_title_ids = {_normalize(item) for item in title_ids or []}
        transition_title_ids = {
            *(_normalize(item) for item in tariff_title_ids),
            _normalize(TARIFF_AMENDMENT_REGISTER_ID),
        }
        if title_ids is not None and not (requested_title_ids & transition_title_ids):
            return None
        if not c98_sources:
            raise StaleIndexError(
                f"Customs Tariff Act {TARIFF_COMPILATION} metadata is missing; re-ingest the corpus"
            )

        sources_by_register: dict[str, SourceVersion] = {}
        for source in sources:
            sources_by_register.setdefault(_normalize(source.register_id), source)

        amendment_key = _normalize(TARIFF_AMENDMENT_REGISTER_ID)
        amendment = sources_by_register.get(amendment_key)
        for tariff in c98_sources:
            relationship_ids = {
                _normalize(item) for item in tariff.unincorporated_amendment_register_ids
            }
            if amendment_key not in relationship_ids or amendment is None:
                raise StaleIndexError(
                    f"{tariff.title} {TARIFF_COMPILATION} is missing mandatory "
                    f"currency metadata for {TARIFF_AMENDMENT_REGISTER_ID}; "
                    "re-ingest the corpus"
                )
            if (
                amendment.amendment_status != "unincorporated"
                or amendment.effective_from != TARIFF_AMENDMENT_COMMENCEMENT
            ):
                raise StaleIndexError(
                    f"currency metadata for {TARIFF_AMENDMENT_REGISTER_ID} does not "
                    "match its required unincorporated status and 2026-07-01 "
                    "commencement; re-ingest the corpus"
                )
        assert amendment is not None
        tariff = c98_sources[0]
        return _TariffTransition(
            tariff_title_ids=tariff_title_ids,
            effective_date_scopes=(
                EffectiveDateScope(tariff_title_ids, TARIFF_COMPILATION_CUTOFF),
                EffectiveDateScope(
                    (TARIFF_AMENDMENT_REGISTER_ID,),
                    research_date,
                ),
            ),
            warning=(
                f"Currency warning: {tariff.title} compilation {TARIFF_COMPILATION} "
                "must be read with commenced but unincorporated amending Act "
                f"{amendment.register_id} for research on or after "
                f"{amendment.effective_from.isoformat()}."
            ),
        )


def _render_hit(hit: SearchHit) -> str:
    record = hit.record
    effective_to = record.effective_to.isoformat() if record.effective_to else "open"
    compilation = _compilation_label(record.compilation_number)
    lines = [
        f"[LEGISLATION {record.chunk_id}]",
        f"Title: {record.title}",
        f"Title ID: {record.title_id}",
        f"Register ID: {record.register_id}",
        f"Compilation: {compilation}",
        f"Effective: {record.effective_from.isoformat()} to {effective_to}",
        f"Provision: {record.provision} — {record.heading}",
    ]
    if hit.alignment is not None:
        page = hit.alignment.pdf_page_start
        lines.append(f"Authorised PDF: {hit.alignment.source_pdf}; page: {page or 'unmapped'}")
        if hit.alignment.highlight_quote:
            lines.append(f"Highlight quote: {hit.alignment.highlight_quote}")
    lines.extend(("Text:", record.text, f"[/LEGISLATION {record.chunk_id}]"))
    return "\n".join(lines)


def _is_customs_tariff(source: SourceVersion) -> bool:
    return "customs tariff act" in _normalize(source.title)


def _compilation_label(compilation_number: str | None) -> str:
    if not compilation_number:
        return "uncompiled"
    normalized = compilation_number.strip()
    return normalized if normalized.casefold().startswith("c") else f"C{normalized}"


def _normalize(value: str) -> str:
    return value.strip().casefold()


def _normalize_title_ids(title_ids: list[str] | None) -> list[str] | None:
    if title_ids is None:
        return None
    normalized: list[str] = []
    seen: set[str] = set()
    for title_id in title_ids:
        canonical = title_id.strip().upper()
        if not canonical:
            raise ValueError("title IDs must not be empty")
        if canonical not in seen:
            normalized.append(canonical)
            seen.add(canonical)
    return normalized
