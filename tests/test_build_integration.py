from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path

from customs_rag.index import (
    HybridEmbedding,
    QdrantHybridStore,
    SearchFilters,
    make_index_metadata,
)
from customs_rag.models import ProvisionRecord
from customs_rag.settings import Settings

FIXTURE_PATH = Path(__file__).parent / "fixtures/index-record.jsonl"


class DeterministicEmbedder:
    def embed_documents(self, texts: Sequence[str]) -> list[HybridEmbedding]:
        return [HybridEmbedding([1.0, 0.0], [101], [1.0]) for _ in texts]

    def embed_query(self, text: str) -> HybridEmbedding:
        del text
        return HybridEmbedding([1.0, 0.0], [101], [1.0])


def test_single_fixture_builds_and_searches_a_real_embedded_index(tmp_path: Path) -> None:
    settings = Settings.from_root(tmp_path)
    settings.normalized_path.parent.mkdir(parents=True)
    settings.normalized_path.write_bytes(FIXTURE_PATH.read_bytes())
    records = [
        ProvisionRecord.model_validate_json(line)
        for line in settings.normalized_path.read_text(encoding="utf-8").splitlines()
        if line
    ]
    store = QdrantHybridStore(settings, embedder=DeterministicEmbedder())

    try:
        store.build(records, make_index_metadata(settings, len(records)))
        hits = store.search(
            "collector authority goods",
            SearchFilters(
                title_ids=["C1901A00006"],
                as_of=date(2026, 3, 28),
                operative_only=True,
            ),
            limit=1,
        )
    finally:
        store.close()

    assert [hit.chunk_id for hit in hits] == ["C1901A00006:1:v1:c1"]
