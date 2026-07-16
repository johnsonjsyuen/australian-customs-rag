"""Validated retrieval rules shared by the web, CLI, and MCP adapters."""

from __future__ import annotations

import re
from collections.abc import Callable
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
_PROVISION_REFERENCE = re.compile(
    r"\b(?P<kind>sections?|subsections?|regulations?|subregulations?|regs?|ss?|rr?|items?)"
    r"\s+(?P<provision>[0-9]+[0-9a-z]*(?:\.[0-9a-z]+)*)",
    re.IGNORECASE,
)
_PROVISION_REFERENCE_TAIL = re.compile(
    r"\s*(?:,\s*(?:and\s+)?|\band\s+)"
    r"(?P<provision>[0-9]+[0-9a-z]*(?:\.[0-9a-z]+)*)",
    re.IGNORECASE,
)
_REGULATION_REFERENCE_KINDS = {
    "r",
    "reg",
    "regs",
    "regulation",
    "regulations",
    "rr",
    "subregulation",
    "subregulations",
}
_SECTION_REFERENCE_KINDS = {
    "s",
    "section",
    "sections",
    "ss",
    "subsection",
    "subsections",
}
_TARIFF_QUERY = re.compile(
    r"\btariff\b|\bC98\b",
    re.IGNORECASE,
)
_TARIFF_CODE = re.compile(
    r"(?<!\d)(?P<code>\d{4}(?:\.\d{2}\.\d{2}|\d{4}))(?!\d)"
)
_TARIFF_CODE_CONTEXT_PREFIX = re.compile(
    r"(?:\bclassification(?:\s+code)?|\bhs(?:\s+(?:classification|code))?|"
    r"\bcommodity[\s-]+code)\s*[:#-]?\s*$",
    re.IGNORECASE,
)
_TARIFF_CODE_CONTEXT_SUFFIX = re.compile(
    r"^\s*[:#-]?\s*(?:classification(?:\s+code)?|hs(?:\s+(?:classification|code))?|"
    r"commodity[\s-]+code)\b",
    re.IGNORECASE,
)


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
        today: Callable[[], date] = date.today,
    ) -> None:
        self.repository = repository
        self.store = store
        self.context_limit = context_limit
        self._today = today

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
        research_date = as_of or self._today()
        tariff_transition = self._tariff_transition(normalized_title_ids, research_date)
        filters = SearchFilters(
            title_ids=normalized_title_ids,
            as_of=research_date,
            operative_only=operative_only,
            effective_date_scopes=(
                tariff_transition.effective_date_scopes if tariff_transition else ()
            ),
        )
        ranked = self.store.search(query, filters, limit=min(100, top_k * 4))
        exact_hits = self._explicit_provision_hits(
            query,
            normalized_title_ids,
            research_date,
        )
        ranked_hits = [self._enrich(item) for item in ranked[:top_k]]
        hits: list[SearchHit] = []
        seen_chunk_ids: set[str] = set()
        for hit in [*exact_hits, *ranked_hits]:
            if hit.record.chunk_id not in seen_chunk_ids:
                hits.append(hit)
                seen_chunk_ids.add(hit.record.chunk_id)
        transition_title_ids = {
            *(_normalize(item) for item in tariff_transition.tariff_title_ids),
            _normalize(TARIFF_AMENDMENT_REGISTER_ID),
        } if tariff_transition is not None else set()
        tariff_relevant = tariff_transition is not None and (
            _query_identifies_tariff(query)
            or (
                normalized_title_ids is not None
                and bool(
                    {_normalize(item) for item in normalized_title_ids}
                    & transition_title_ids
                )
            )
            or any(
                _normalize(hit.record.title_id) in transition_title_ids
                for hit in [*exact_hits, *ranked_hits]
            )
        )
        if tariff_relevant:
            amendment_hits = self._customs_tariff_amendment_hits(research_date)
            hits.extend(
                hit for hit in amendment_hits if hit.record.chunk_id not in seen_chunk_ids
            )
        warnings = (
            [tariff_transition.warning]
            if tariff_transition is not None and tariff_relevant
            else []
        )
        return SearchResponse(query=query, hits=hits, warnings=warnings)

    def get_provision(
        self,
        title_id: str,
        provision: str,
        as_of: date | None = None,
    ) -> SearchHit | None:
        """Return an exact complete provision with its first-child PDF mapping."""

        normalized_title = title_id.strip().upper()
        research_date = as_of or self._today()
        transition = self._tariff_transition([normalized_title], research_date)
        lookup_date = research_date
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
        research_date = as_of or self._today()
        transition = self._tariff_transition(
            [normalized_title] if normalized_title is not None else None,
            research_date,
        )
        records = self.repository.find_defined_term(term, title_id, research_date)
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

    def build_context(
        self,
        response: SearchResponse,
        *,
        research_date: date | None = None,
    ) -> PromptContext:
        """Render complete ranked records without crossing the configured cap."""

        resolved_research_date = research_date or self._today()
        rendered_hits = [
            (hit, _render_hit(hit), _is_mandatory_tariff_amendment(hit))
            for hit in response.hits
        ]
        mandatory_blocks = [block for _, block, mandatory in rendered_hits if mandatory]
        if len("\n\n".join(mandatory_blocks)) > self.context_limit:
            raise ValueError(
                f"mandatory {TARIFF_AMENDMENT_REGISTER_ID} Customs Tariff Act "
                f"amendment context exceeds context_limit of {self.context_limit} characters"
            )
        blocks: list[str] = []
        allowed_chunk_ids: set[str] = set()
        nonmandatory_prefix_exhausted = False
        for index, (hit, block, mandatory) in enumerate(rendered_hits):
            future_mandatory_blocks = [
                future_block
                for _, future_block, future_mandatory in rendered_hits[index + 1 :]
                if future_mandatory
            ]
            if not mandatory:
                if nonmandatory_prefix_exhausted:
                    continue
                if len(
                    "\n\n".join([*blocks, block, *future_mandatory_blocks])
                ) > self.context_limit:
                    nonmandatory_prefix_exhausted = True
                    continue
            blocks.append(block)
            allowed_chunk_ids.add(hit.record.chunk_id)
        return PromptContext(
            rendered_context="\n\n".join(blocks),
            research_date=resolved_research_date,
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

    def _customs_tariff_amendment_hits(self, research_date: date) -> list[SearchHit]:
        records = [
            record
            for record in self.repository.records
            if _normalize(record.title_id) == _normalize(TARIFF_AMENDMENT_REGISTER_ID)
            and "customs tariff act" in _normalize(record.part or "")
            and record.operative
            and record.effective_from <= research_date
            and (record.effective_to is None or research_date <= record.effective_to)
        ]
        if not records:
            raise StaleIndexError(
                f"{TARIFF_AMENDMENT_REGISTER_ID} has no operative Customs Tariff Act "
                "amendment records for the research date; re-ingest the corpus"
            )
        return [
            SearchHit(
                record=record,
                alignment=self.repository.alignment_for(record.chunk_id),
                score=0.0,
            )
            for record in records
        ]

    def _explicit_provision_hits(
        self,
        query: str,
        title_ids: list[str] | None,
        research_date: date,
    ) -> list[SearchHit]:
        references: list[tuple[str, str]] = []
        seen_references: set[tuple[str, str]] = set()
        for match in _PROVISION_REFERENCE.finditer(query):
            kind = _normalize(match.group("kind"))
            grouped_provisions = [match.group("provision")]
            tail_end = match.end()
            while tail := _PROVISION_REFERENCE_TAIL.match(query, tail_end):
                grouped_provisions.append(tail.group("provision"))
                tail_end = tail.end()
            for provision in grouped_provisions:
                reference = (kind, provision)
                if reference not in seen_references:
                    references.append(reference)
                    seen_references.add(reference)
        if not references:
            return []
        sources = self.repository.list_sources()
        hits: list[SearchHit] = []
        seen_chunk_ids: set[str] = set()
        for kind, provision in references:
            candidate_title_ids = title_ids if title_ids is not None else list(
                dict.fromkeys(source.title_id for source in sources)
            )
            if kind in _REGULATION_REFERENCE_KINDS:
                matching_title_ids = {
                    _normalize(source.title_id)
                    for source in sources
                    if source.instrument_kind == "regulation"
                }
                candidate_title_ids = [
                    title_id
                    for title_id in candidate_title_ids
                    if _normalize(title_id) in matching_title_ids
                ]
            elif kind in _SECTION_REFERENCE_KINDS:
                matching_title_ids = {
                    _normalize(source.title_id)
                    for source in sources
                    if source.instrument_kind != "regulation"
                }
                candidate_title_ids = [
                    title_id
                    for title_id in candidate_title_ids
                    if _normalize(title_id) in matching_title_ids
                ]
            for title_id in candidate_title_ids:
                hit = self.get_provision(title_id, provision, research_date)
                if hit is not None and hit.record.chunk_id not in seen_chunk_ids:
                    hits.append(hit)
                    seen_chunk_ids.add(hit.record.chunk_id)
        return hits

    def _tariff_transition(
        self,
        title_ids: list[str] | None,
        as_of: date | None,
    ) -> _TariffTransition | None:
        sources = self.repository.list_sources()
        tariff_sources = [source for source in sources if _is_customs_tariff(source)]
        if not tariff_sources:
            return None

        research_date = as_of or self._today()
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


def _is_mandatory_tariff_amendment(hit: SearchHit) -> bool:
    record = hit.record
    return (
        _normalize(record.title_id) == _normalize(TARIFF_AMENDMENT_REGISTER_ID)
        and "customs tariff act" in _normalize(record.part or "")
    )


def _query_identifies_tariff(query: str) -> bool:
    if _TARIFF_QUERY.search(query):
        return True
    return any(
        not _is_plausible_calendar_date(match.group("code"))
        or _tariff_code_has_context(query, match)
        for match in _TARIFF_CODE.finditer(query)
    )


def _tariff_code_has_context(query: str, match: re.Match[str]) -> bool:
    return bool(
        _TARIFF_CODE_CONTEXT_PREFIX.search(query[: match.start()])
        or _TARIFF_CODE_CONTEXT_SUFFIX.search(query[match.end() :])
    )


def _is_plausible_calendar_date(value: str) -> bool:
    compact = value.replace(".", "")
    candidates = [(int(compact[:4]), int(compact[4:6]), int(compact[6:]))]
    if "." not in value:
        candidates.append((int(compact[4:]), int(compact[2:4]), int(compact[:2])))
    for year, month, day in candidates:
        if not 1800 <= year <= 2200:
            continue
        try:
            date(year, month, day)
        except ValueError:
            continue
        return True
    return False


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
