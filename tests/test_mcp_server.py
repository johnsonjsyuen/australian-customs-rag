from __future__ import annotations

import json
import tomllib
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from customs_rag.mcp_server import create_mcp_server
from customs_rag.models import PdfAlignment, ProvisionRecord, SearchHit, SearchResponse
from customs_rag.repository import CorpusRepository


def make_record(**updates: Any) -> ProvisionRecord:
    values: dict[str, Any] = {
        "title": "Customs Tariff Act 1995",
        "title_id": "C2004A04997",
        "register_id": "C2026C00158",
        "compilation_number": "98",
        "compilation_date": date(2026, 4, 1),
        "effective_from": date(2026, 4, 1),
        "effective_to": date(2026, 6, 30),
        "volume": 1,
        "source_docx": "corpus/raw/tariff.docx",
        "source_pdf": "corpus/raw/tariff.pdf",
        "source_url": "https://www.legislation.gov.au/C2026C00158",
        "instrument_kind": "act",
        "provision": "0101.21.00",
        "heading": "Pure-bred breeding animals",
        "source_text": "Free",
        "record_kind": "tariff_item",
        "unincorporated_amendment_register_ids": ["C2026A00059"],
    }
    values.update(updates)
    return ProvisionRecord.from_text(**values)


class FakeRetrieval:
    def __init__(self, record: ProvisionRecord, alignment: PdfAlignment) -> None:
        self.record = record
        self.hit = SearchHit(record=record, alignment=alignment, score=0.88)
        self.calls: list[tuple[str, object]] = []

    def search(
        self,
        query: str,
        title_ids: list[str] | None = None,
        as_of: date | None = None,
        top_k: int = 8,
        operative_only: bool = True,
    ) -> SearchResponse:
        if not query.strip():
            raise ValueError("query must not be empty")
        if not 1 <= top_k <= 25:
            raise ValueError("top_k must be between 1 and 25")
        self.calls.append(
            (
                "search",
                {
                    "query": query,
                    "title_ids": title_ids,
                    "as_of": as_of,
                    "top_k": top_k,
                    "operative_only": operative_only,
                },
            )
        )
        return SearchResponse(
            query=query,
            hits=[self.hit],
            warnings=["C98 must be read with C2026A00059"],
        )

    def get_provision(
        self, title_id: str, provision: str, as_of: date | None = None
    ) -> SearchHit | None:
        self.calls.append(("get", (title_id, provision, as_of)))
        return self.hit

    def find_defined_term(
        self, term: str, title_id: str | None = None, as_of: date | None = None
    ) -> list[SearchHit]:
        self.calls.append(("term", (term, title_id, as_of)))
        return [self.hit]


@pytest.fixture
def mcp_fixture() -> tuple[object, FakeRetrieval, CorpusRepository, ProvisionRecord]:
    record = make_record()
    assert record.source_pdf is not None
    alignment = PdfAlignment(
        chunk_id=record.chunk_id,
        source_pdf=record.source_pdf,
        pdf_page_start=77,
        pdf_page_end=77,
        highlight_quote="0101.21.00 Pure-bred breeding animals Free",
        alignment_confidence=0.96,
    )
    repository = CorpusRepository([record], [alignment])
    retrieval = FakeRetrieval(record, alignment)
    return create_mcp_server(retrieval, repository), retrieval, repository, record


@pytest.mark.asyncio
async def test_mcp_exposes_only_the_five_read_only_tools(
    mcp_fixture: tuple[object, FakeRetrieval, CorpusRepository, ProvisionRecord],
) -> None:
    server, _, _, _ = mcp_fixture

    tools = await server.list_tools()  # type: ignore[attr-defined]

    assert {tool.name for tool in tools} == {
        "search_customs_law",
        "get_provision",
        "find_defined_term",
        "get_chunk",
        "list_legislation_versions",
    }


@pytest.mark.asyncio
async def test_mcp_search_delegates_validated_inputs_and_returns_json_mode_model(
    mcp_fixture: tuple[object, FakeRetrieval, CorpusRepository, ProvisionRecord],
) -> None:
    server, retrieval, _, record = mcp_fixture

    result = await server.call_tool(  # type: ignore[attr-defined]
        "search_customs_law",
        {
            "query": "duty for breeding horses",
            "title_ids": ["C2004A04997"],
            "as_of": "2026-07-01",
            "top_k": 4,
            "operative_only": True,
        },
    )
    result = _structured(result)

    assert result["hits"][0]["record"]["chunk_id"] == record.chunk_id
    assert "C2026A00059" in result["warnings"][0]
    assert retrieval.calls == [
        (
            "search",
            {
                "query": "duty for breeding horses",
                "title_ids": ["C2004A04997"],
                "as_of": date(2026, 7, 1),
                "top_k": 4,
                "operative_only": True,
            },
        )
    ]


@pytest.mark.asyncio
async def test_mcp_exact_tools_and_repository_tools_return_json_mode_values(
    mcp_fixture: tuple[object, FakeRetrieval, CorpusRepository, ProvisionRecord],
) -> None:
    server, _, _, record = mcp_fixture

    provision = await server.call_tool(  # type: ignore[attr-defined]
        "get_provision",
        {"title_id": record.title_id, "provision": record.provision, "as_of": "2026-07-01"},
    )
    terms = await server.call_tool(  # type: ignore[attr-defined]
        "find_defined_term", {"term": "rate reduction period"}
    )
    chunk = await server.call_tool(  # type: ignore[attr-defined]
        "get_chunk", {"chunk_id": record.chunk_id}
    )
    sources = await server.call_tool(  # type: ignore[attr-defined]
        "list_legislation_versions", {}
    )
    provision = _structured(provision)
    terms = _structured(terms)
    chunk = _structured(chunk)
    sources = _structured(sources)

    assert provision["record"]["effective_from"] == "2026-04-01"
    assert terms[0]["record"]["chunk_id"] == record.chunk_id
    assert chunk["chunk_id"] == record.chunk_id
    assert sources[0]["source_id"] == "c2026c00158-v1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments, expected",
    [
        ({"query": "goods", "as_of": "01-07-2026"}, "YYYY-MM-DD"),
        ({"query": "goods", "as_of": "20260701"}, "YYYY-MM-DD"),
        ({"query": "goods", "top_k": 26}, "top_k"),
        ({"query": "   "}, "empty"),
    ],
)
async def test_mcp_search_rejects_invalid_arguments(
    mcp_fixture: tuple[object, FakeRetrieval, CorpusRepository, ProvisionRecord],
    arguments: dict[str, object],
    expected: str,
) -> None:
    server, _, _, _ = mcp_fixture

    with pytest.raises(Exception, match=expected):
        await server.call_tool("search_customs_law", arguments)  # type: ignore[attr-defined]


def test_project_codex_config_keeps_customs_mcp_disabled_by_default() -> None:
    root = Path(__file__).parents[1]
    config = tomllib.loads((root / ".codex/config.toml").read_text(encoding="utf-8"))
    rules = (root / "AGENTS.md").read_text(encoding="utf-8")

    assert config["mcp_servers"]["customs_law"] == {
        "command": "uv",
        "args": ["run", "--project", ".", "customs-rag-mcp"],
        "required": True,
        "enabled": False,
    }
    assert "/Users/" not in rules
    assert "retrieve" in rules.casefold()
    assert "C2026A00059" in rules
    assert "not legal advice" in rules.casefold()


def test_smoke_evaluation_covers_each_checked_in_instrument() -> None:
    path = Path(__file__).parents[1] / "eval/smoke.jsonl"
    cases = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    assert {(case["expected_title_id"], case["expected_provision"]) for case in cases} == {
        ("C1901A00006", "71AAAI"),
        ("F2015L00375", "4"),
        ("C2004A04997", "0101.21.00"),
        ("C2026A00059", "Schedule 1 item 1"),
    }
    assert all(1 <= case["max_rank"] <= 25 for case in cases)


def _structured(result: object) -> Any:
    if isinstance(result, tuple):
        structured = result[1]
        if isinstance(structured, dict) and set(structured) == {"result"}:
            return structured["result"]
        return structured
    return result
