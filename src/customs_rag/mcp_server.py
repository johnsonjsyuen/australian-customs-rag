"""Five read-only MCP tools over the shared legislation retrieval services."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Protocol

from mcp.server.fastmcp import FastMCP

from customs_rag.index import QdrantHybridStore
from customs_rag.models import ProvisionRecord, SearchHit, SearchResponse, SourceVersion
from customs_rag.repository import CorpusRepository
from customs_rag.service import RetrievalService
from customs_rag.settings import Settings


class RetrievalApi(Protocol):
    def search(
        self,
        query: str,
        title_ids: list[str] | None = None,
        as_of: date | None = None,
        top_k: int = 8,
        operative_only: bool = True,
    ) -> SearchResponse: ...

    def get_provision(
        self,
        title_id: str,
        provision: str,
        as_of: date | None = None,
    ) -> SearchHit | None: ...

    def find_defined_term(
        self,
        term: str,
        title_id: str | None = None,
        as_of: date | None = None,
    ) -> list[SearchHit]: ...


class RepositoryApi(Protocol):
    def get_chunk(self, chunk_id: str) -> ProvisionRecord | None: ...

    def list_sources(self) -> list[SourceVersion]: ...


def create_mcp_server(retrieval: RetrievalApi, repository: RepositoryApi) -> FastMCP:
    """Create exactly the approved read-only legislation tool surface."""

    server = FastMCP(
        "Australian Customs Legislation",
        instructions=(
            "Read-only retrieval over checked-in Australian customs legislation. "
            "Cite returned version metadata and preserve currency warnings."
        ),
    )

    @server.tool()
    def search_customs_law(
        query: str,
        title_ids: list[str] | None = None,
        as_of: str | None = None,
        top_k: int = 8,
        operative_only: bool = True,
    ) -> dict[str, object]:
        """Search customs legislation with hybrid dense and BM25 retrieval."""

        response = retrieval.search(
            query,
            title_ids=title_ids,
            as_of=_parse_date(as_of),
            top_k=top_k,
            operative_only=operative_only,
        )
        return response.model_dump(mode="json")

    @server.tool()
    def get_provision(
        title_id: str,
        provision: str,
        as_of: str | None = None,
    ) -> dict[str, object] | None:
        """Get one complete exact provision by title ID and provision label."""

        hit = retrieval.get_provision(title_id, provision, _parse_date(as_of))
        return hit.model_dump(mode="json") if hit is not None else None

    @server.tool()
    def find_defined_term(
        term: str,
        title_id: str | None = None,
        as_of: str | None = None,
    ) -> list[dict[str, object]]:
        """Find exact definition records, optionally scoped by title and date."""

        hits = retrieval.find_defined_term(term, title_id, _parse_date(as_of))
        return [hit.model_dump(mode="json") for hit in hits]

    @server.tool()
    def get_chunk(chunk_id: str) -> dict[str, object] | None:
        """Get one deterministic normalized retrieval chunk by ID."""

        record = repository.get_chunk(chunk_id)
        return record.model_dump(mode="json") if record is not None else None

    @server.tool()
    def list_legislation_versions() -> list[dict[str, object]]:
        """List every downloaded register version and authorised PDF volume."""

        return [source.model_dump(mode="json") for source in repository.list_sources()]

    return server


def main() -> None:
    """Run the project MCP server over stdio from the repository root."""

    settings = Settings.from_root(Path.cwd())
    repository = CorpusRepository.load(settings.normalized_path, settings.alignment_path)
    store = QdrantHybridStore(settings)
    retrieval = RetrievalService(
        repository,
        store,
        context_limit=settings.context_limit,
    )
    server = create_mcp_server(retrieval, repository)
    try:
        server.run(transport="stdio")
    finally:
        store.close()


def _parse_date(value: str | None) -> date | None:
    if value is None:
        return None
    normalized = value.strip()
    try:
        parsed = date.fromisoformat(normalized)
    except ValueError as error:
        raise ValueError("as_of must use YYYY-MM-DD") from error
    if parsed.isoformat() != normalized:
        raise ValueError("as_of must use YYYY-MM-DD")
    return parsed


if __name__ == "__main__":
    main()
