"""Deterministic DOCX-record to authorised-PDF page alignment."""

from __future__ import annotations

import re
from _thread import LockType
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock, RLock

import pymupdf

from customs_rag.models import (
    MAX_CITATION_QUOTE_CHARS,
    PdfAlignment,
    ProvisionRecord,
)

_DASHES = "\u001e\u2010\u2011\u2012\u2013\u2014\u2212"
_SPACES = "\u00a0\u2007\u202f"
_DASH_TRANSLATION = str.maketrans(_DASHES, "-" * len(_DASHES))
_SPACE_TRANSLATION = str.maketrans(_SPACES, " " * len(_SPACES))
_CONTEXT_WINDOW_CHARS = 400
_CONTEXT_SHINGLE_WORDS = 4


@dataclass(frozen=True)
class _PdfPage:
    number: int
    text: str
    normalized: str
    body_normalized: str


@dataclass(frozen=True)
class _Candidate:
    page: _PdfPage
    score: float
    excerpt_match: bool
    heading_match: bool
    context_match: bool


@dataclass(frozen=True)
class PdfQuoteLocation:
    """One exact authorised-PDF page containing an answer citation quote."""

    page_number: int


@dataclass
class _PathExtractionLock:
    lock: LockType = field(default_factory=Lock)
    users: int = 0


def normalize_pdf_text(text: str) -> str:
    """Normalize common Federal Register and PDF extraction artifacts."""

    normalized = text.replace("\u00ad", "").replace("|", " ")
    normalized = re.sub(r"(?<=\w)-[ \t]*\r?\n[ \t]*(?=\w)", "", normalized)
    normalized = normalized.translate(_DASH_TRANSLATION)
    normalized = normalized.translate(_SPACE_TRANSLATION)
    normalized = re.sub(r"(?<=\w)-(?=\w)", "", normalized)
    return re.sub(r"\s+", " ", normalized).strip().casefold()


def extract_pdf_pages(pdf_path: Path) -> tuple[list[_PdfPage], dict[int, list[str]]]:
    """Extract one-based page text and normalized bookmark titles."""

    pages: list[_PdfPage] = []
    bookmarks: dict[int, list[str]] = {}
    with pymupdf.open(str(pdf_path)) as document:
        for entry in document.get_toc(simple=True):
            if len(entry) < 3:
                continue
            page_number = int(entry[2])
            if page_number < 1:
                continue
            bookmarks.setdefault(page_number, []).append(normalize_pdf_text(str(entry[1])))
        for index, page in enumerate(document, start=1):
            text = page.get_text("text")
            body_clip = pymupdf.Rect(0, 90, page.rect.width, page.rect.height - 70)
            body_text = page.get_text("text", clip=body_clip)
            pages.append(
                _PdfPage(
                    number=index,
                    text=text,
                    normalized=normalize_pdf_text(text),
                    body_normalized=normalize_pdf_text(body_text),
                )
            )
    return pages, bookmarks


def choose_distinctive_excerpt(record: ProvisionRecord, max_chars: int) -> str:
    """Choose a stable source line that can be highlighted on a single page."""

    lines = [line.strip() for line in record.text.splitlines()[1:] if line.strip()]
    if not lines:
        return ""
    raw_provision = _raw_provision(record.provision)
    provision_lines = [
        line for line in lines if normalize_pdf_text(raw_provision) in normalize_pdf_text(line)
    ]
    if record.record_kind == "tariff_item" and provision_lines:
        line = provision_lines[-1]
    else:
        line = lines[0]
    if len(line) <= max_chars:
        return line
    excerpt = line[-max_chars:]
    if " " in excerpt:
        excerpt = excerpt.split(" ", 1)[1]
    return excerpt.rstrip(" ,;:") or line[-max_chars:]


class PdfQuoteLocator:
    """Resolve answer-specific quotes within trusted authorised PDF sources."""

    def __init__(self, root: Path, *, cache_entries: int = 2) -> None:
        if cache_entries < 1:
            raise ValueError("cache_entries must be positive")
        self.root = root.resolve()
        self.cache_entries = cache_entries
        self._cache: OrderedDict[
            Path,
            tuple[
                tuple[int, int, int, int, int],
                tuple[list[_PdfPage], dict[int, list[str]]],
            ],
        ] = OrderedDict()
        self._lock = RLock()
        self._path_locks: dict[Path, _PathExtractionLock] = {}

    def locate(
        self,
        record: ProvisionRecord,
        alignment: PdfAlignment | None,
        quote: str,
    ) -> PdfQuoteLocation | None:
        """Return a unique contextual page, then fall back to anchor distance."""

        if len(quote) > MAX_CITATION_QUOTE_CHARS:
            raise ValueError(
                f"citation quote must be at most {MAX_CITATION_QUOTE_CHARS} characters"
            )
        normalized_quote = normalize_pdf_text(quote)
        if not normalized_quote:
            raise ValueError("citation quote must not be empty")
        if normalized_quote not in normalize_pdf_text(record.text):
            raise ValueError(
                f"citation quote is not present in cited chunk {record.chunk_id!r}"
            )

        pdf_path = self._trusted_pdf_path(record, alignment)
        pages, _bookmarks = self._extraction_for(pdf_path)
        matched_pages = [
            page for page in pages if normalized_quote in page.normalized
        ]
        if not matched_pages:
            return None
        if len(matched_pages) == 1:
            return PdfQuoteLocation(page_number=matched_pages[0].number)

        context_fragments = _record_context_fragments(record, normalized_quote)
        context_scores = {
            page.number: sum(
                len(fragment)
                for fragment in context_fragments
                if fragment in page.normalized
            )
            for page in matched_pages
        }
        best_context_score = max(context_scores.values(), default=0)
        if best_context_score > 0:
            contextual_matches = [
                page_number
                for page_number, score in context_scores.items()
                if score == best_context_score
            ]
            if len(contextual_matches) == 1:
                return PdfQuoteLocation(page_number=contextual_matches[0])
            return None

        anchor = alignment.pdf_page_start if alignment is not None else None
        if anchor is None:
            return None
        nearest_distance = min(
            abs(page.number - anchor) for page in matched_pages
        )
        nearest = [
            page.number
            for page in matched_pages
            if abs(page.number - anchor) == nearest_distance
        ]
        if len(nearest) != 1:
            return None
        return PdfQuoteLocation(page_number=nearest[0])

    def _trusted_pdf_path(
        self,
        record: ProvisionRecord,
        alignment: PdfAlignment | None,
    ) -> Path:
        if (
            alignment is not None
            and record.source_pdf is not None
            and alignment.source_pdf != record.source_pdf
        ):
            raise ValueError(
                f"citation PDF does not match cited chunk {record.chunk_id!r}"
            )
        source_pdf = (
            alignment.source_pdf
            if alignment is not None
            else record.source_pdf
        )
        if not source_pdf:
            raise ValueError(f"citation {record.chunk_id!r} has no source PDF")
        candidate = (self.root / source_pdf).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as error:
            raise ValueError(
                f"citation PDF is outside the repository root: {source_pdf!r}"
            ) from error
        if candidate.suffix.casefold() != ".pdf" or not candidate.is_file():
            raise ValueError(
                f"authorised PDF is unavailable for cited chunk {record.chunk_id!r}"
            )
        return candidate

    def _extraction_for(
        self,
        pdf_path: Path,
    ) -> tuple[list[_PdfPage], dict[int, list[str]]]:
        key = pdf_path.resolve()
        with self._lock:
            path_lock = self._path_locks.get(key)
            if path_lock is None:
                path_lock = _PathExtractionLock()
                self._path_locks[key] = path_lock
            path_lock.users += 1
        try:
            with path_lock.lock:
                stat = key.stat()
                signature = (
                    stat.st_dev,
                    stat.st_ino,
                    stat.st_size,
                    stat.st_mtime_ns,
                    stat.st_ctime_ns,
                )
                with self._lock:
                    cached = self._cache.pop(key, None)
                    if cached is not None and cached[0] == signature:
                        self._cache[key] = cached
                        return cached[1]
                extraction = extract_pdf_pages(key)
                with self._lock:
                    self._cache[key] = (signature, extraction)
                    while len(self._cache) > self.cache_entries:
                        self._cache.popitem(last=False)
                return extraction
        finally:
            with self._lock:
                path_lock.users -= 1
                if path_lock.users == 0:
                    self._path_locks.pop(key, None)


def _record_context_fragments(
    record: ProvisionRecord,
    normalized_quote: str,
) -> set[str]:
    body_lines = record.text.splitlines()[1:]
    normalized_body = normalize_pdf_text("\n".join(body_lines))
    fragments: set[str] = set()
    search_from = 0
    while True:
        quote_start = normalized_body.find(normalized_quote, search_from)
        if quote_start < 0:
            break
        before = normalized_body[
            max(0, quote_start - _CONTEXT_WINDOW_CHARS):quote_start
        ]
        quote_end = quote_start + len(normalized_quote)
        after = normalized_body[
            quote_end:quote_end + _CONTEXT_WINDOW_CHARS
        ]
        fragments.update(_word_shingles(before.split()[-40:]))
        fragments.update(_word_shingles(after.split()[:40]))
        search_from = quote_end

    heading = normalize_pdf_text(
        " ".join(
            item
            for item in (_raw_provision(record.provision), record.heading.strip())
            if item
        )
    )
    if heading:
        fragments.add(heading)
    return fragments


def _word_shingles(tokens: list[str]) -> set[str]:
    return {
        " ".join(tokens[index:index + _CONTEXT_SHINGLE_WORDS])
        for index in range(len(tokens) - _CONTEXT_SHINGLE_WORDS + 1)
    }


class PdfAligner:
    """Align deterministic provision chunks to one-based authorised PDF pages."""

    def __init__(self, excerpt_chars: int = 180) -> None:
        if excerpt_chars < 1:
            raise ValueError("excerpt_chars must be positive")
        self.excerpt_chars = excerpt_chars
        self._cache: OrderedDict[
            Path, tuple[list[_PdfPage], dict[int, list[str]]]
        ] = OrderedDict()

    def align(self, record: ProvisionRecord, pdf_path: Path) -> PdfAlignment:
        pages, bookmarks = self._extraction_for(pdf_path)
        raw_provision = _raw_provision(record.provision)
        heading_quote = " ".join(
            item for item in (raw_provision, record.heading.strip()) if item
        )
        normalized_heading = normalize_pdf_text(heading_quote)
        excerpt = choose_distinctive_excerpt(record, self.excerpt_chars)
        normalized_excerpt = normalize_pdf_text(excerpt)

        bookmark_pages = {
            page_number
            for page_number, titles in bookmarks.items()
            if any(
                normalized_heading
                and (
                    normalized_heading in title
                    or title in normalized_heading
                )
                for title in titles
            )
        }
        context_pattern = _section_context_pattern(record)
        heading_pages = {
            page.number
            for page in pages
            if normalized_heading
            and normalized_heading in page.body_normalized
            and not _looks_like_contents(page.normalized)
        }
        anchor_pages = bookmark_pages or heading_pages
        candidates = [
            _rank_page(
                page,
                normalized_heading,
                normalized_excerpt,
                page.number in bookmark_pages,
                record.chunk_index == 1,
                bool(context_pattern and context_pattern.search(page.normalized)),
            )
            for page in pages
        ]
        matched = [candidate for candidate in candidates if candidate.score >= 0.5]
        if anchor_pages:
            anchor = min(anchor_pages)
            nearby = [
                candidate
                for candidate in matched
                if anchor <= candidate.page.number <= anchor + 100
            ]
            if nearby:
                matched = nearby
        if not matched:
            return PdfAlignment(
                chunk_id=record.chunk_id,
                source_pdf=str(pdf_path),
                alignment_confidence=0,
            )

        direction = 1 if record.chunk_index > 1 else -1
        best = max(
            matched,
            key=lambda candidate: (
                candidate.score,
                int(candidate.context_match),
                direction * candidate.page.number,
            ),
        )
        highlight_quote: str | None = None
        if best.excerpt_match and excerpt:
            highlight_quote = excerpt
        elif best.heading_match and heading_quote:
            highlight_quote = heading_quote
        return PdfAlignment(
            chunk_id=record.chunk_id,
            source_pdf=str(pdf_path),
            pdf_page_start=best.page.number,
            pdf_page_end=best.page.number,
            highlight_quote=highlight_quote,
            alignment_confidence=min(best.score, 1.0),
        )

    def _extraction_for(
        self, pdf_path: Path
    ) -> tuple[list[_PdfPage], dict[int, list[str]]]:
        key = pdf_path.resolve()
        cached = self._cache.pop(key, None)
        if cached is None:
            cached = extract_pdf_pages(pdf_path)
        self._cache[key] = cached
        while len(self._cache) > 2:
            self._cache.popitem(last=False)
        return cached


def _rank_page(
    page: _PdfPage,
    normalized_heading: str,
    normalized_excerpt: str,
    bookmark_match: bool,
    prefer_heading: bool,
    context_match: bool,
) -> _Candidate:
    excerpt_match = bool(
        normalized_excerpt and normalized_excerpt in page.normalized
    )
    heading_match = bool(
        normalized_heading
        and (
            normalized_heading in page.body_normalized
            or normalized_heading in page.normalized
        )
    )
    if excerpt_match and heading_match:
        score = 0.92
    elif heading_match:
        score = 0.72 if prefer_heading else 0.55
    elif excerpt_match:
        score = 0.62 if prefer_heading else 0.82
    else:
        score = 0.0
    if bookmark_match:
        score += 0.08
    if context_match:
        score += 0.08
    if not excerpt_match and _looks_like_contents(page.normalized):
        score -= 0.3
    return _Candidate(
        page=page,
        score=max(score, 0.0),
        excerpt_match=excerpt_match,
        heading_match=heading_match,
        context_match=context_match,
    )


def _looks_like_contents(normalized_text: str) -> bool:
    return "contents" in normalized_text or bool(re.search(r"\.{3,}\s*[0-9]+", normalized_text))


def _raw_provision(provision: str) -> str:
    qualified = re.search(r"\b(?:clause|item)\s+([^\s]+)$", provision, re.IGNORECASE)
    return qualified.group(1) if qualified else provision


def _section_context_pattern(record: ProvisionRecord) -> re.Pattern[str] | None:
    if record.record_kind != "provision" or record.schedule is not None:
        return None
    raw_provision = normalize_pdf_text(_raw_provision(record.provision))
    if not re.fullmatch(r"[0-9]+[a-z]*(?:\.[0-9a-z]+)*", raw_provision):
        return None
    return re.compile(rf"\bsection\s+{re.escape(raw_provision)}(?![0-9a-z.])")
