from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from customs_rag.index import (
    EffectiveDateScope,
    HybridEmbedding,
    HybridStore,
    IndexOwnershipError,
    QdrantHybridStore,
    RankedChunk,
    SearchFilters,
    StaleIndexError,
    _qdrant_filter,
    calculate_corpus_checksum,
    make_index_metadata,
)
from customs_rag.models import IndexMetadata, ProvisionRecord
from customs_rag.settings import Settings


class FakeEmbedder:
    def __init__(self, *, failure: Exception | None = None) -> None:
        self.failure = failure
        self.document_calls: list[list[str]] = []
        self.query_calls: list[str] = []

    def embed_documents(self, texts: Sequence[str]) -> list[HybridEmbedding]:
        self.document_calls.append(list(texts))
        if self.failure is not None:
            raise self.failure
        return [_embedding(text) for text in texts]

    def embed_query(self, text: str) -> HybridEmbedding:
        self.query_calls.append(text)
        if self.failure is not None:
            raise self.failure
        return _embedding(text)


class FakeBackend:
    def __init__(
        self,
        *,
        alias: str = "customs_legislation",
        active_collection: str | None = "customs_legislation__old",
        fail_operation: str | None = None,
        count_override: int | None = None,
    ) -> None:
        self.alias = alias
        self.active_collection = active_collection
        self.fail_operation = fail_operation
        self.count_override = count_override
        self.collections: dict[str, list[object]] = {}
        if active_collection is not None:
            self.collections[active_collection] = [object()]
        self.events: list[str] = []
        self.last_filter: object | None = None
        self.closed = False

    def create_collection(self, collection: str, dense_size: int) -> None:
        self.events.append(f"create:{collection}:{dense_size}")
        if self.fail_operation == "create":
            raise RuntimeError("injected create failure")
        self.collections[collection] = []

    def upsert(self, collection: str, points: Sequence[object]) -> None:
        self.events.append(f"upsert:{collection}:{len(points)}")
        if self.fail_operation == "upsert":
            raise RuntimeError("injected upsert failure")
        self.collections[collection] = list(points)

    def count(self, collection: str) -> int:
        self.events.append(f"count:{collection}")
        if self.fail_operation == "count":
            raise RuntimeError("injected count failure")
        if self.count_override is not None:
            return self.count_override
        return len(self.collections[collection])

    def alias_target(self, alias: str) -> str | None:
        assert alias == self.alias
        self.events.append(f"inspect-alias:{alias}")
        return self.active_collection

    def switch_alias(self, alias: str, collection: str | None) -> None:
        assert alias == self.alias
        self.events.append(f"alias:{collection}")
        if self.fail_operation == "alias":
            raise RuntimeError("injected alias failure")
        self.active_collection = collection

    def delete_collection(self, collection: str) -> None:
        self.events.append(f"delete:{collection}")
        self.collections.pop(collection, None)

    def query(
        self,
        collection: str,
        embedding: HybridEmbedding,
        query_filter: object | None,
        limit: int,
    ) -> list[RankedChunk]:
        self.events.append(f"query:{collection}:{limit}")
        self.last_filter = query_filter
        return [RankedChunk("C1901A00006:71aaai:v1:c1", 0.9)]

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings.from_root(tmp_path)


@pytest.fixture
def records() -> list[ProvisionRecord]:
    return [
        _record(
            title_id="C1901A00006",
            provision="71AAAI",
            text="The Collector may grant an authority to deal with the goods.",
        ),
        _record(
            title_id="F2015L00324",
            provision="4",
            text="This instrument is the Customs Regulation 2015.",
            instrument_kind="regulation",
        ),
    ]


def test_public_store_contracts_are_stable() -> None:
    filters = SearchFilters(
        title_ids=["C1901A00006"],
        as_of=date(2026, 3, 28),
        operative_only=True,
    )
    ranked = RankedChunk(chunk_id="chunk-1", score=0.75)

    assert filters.title_ids == ["C1901A00006"]
    assert ranked == RankedChunk("chunk-1", 0.75)
    assert isinstance(FakeStore(), HybridStore)


@pytest.mark.parametrize("title_ids", [(), ("", "   ")])
def test_effective_date_scope_requires_a_non_blank_title_id(
    title_ids: tuple[str, ...],
) -> None:
    with pytest.raises(ValueError, match="title_ids"):
        EffectiveDateScope(title_ids, date(2026, 7, 1))


def test_qdrant_filter_rejects_overlay_scopes_without_primary_as_of() -> None:
    filters = SearchFilters(
        title_ids=["C2004A04997"],
        effective_date_scopes=(
            EffectiveDateScope(("C2026A00059",), date(2026, 7, 1)),
        ),
    )

    with pytest.raises(ValueError, match="as_of"):
        _qdrant_filter(filters)


def test_checksum_and_metadata_are_deterministic(
    settings: Settings, records: list[ProvisionRecord]
) -> None:
    _write_records(settings.normalized_path, records)
    expected = "sha256:" + hashlib.sha256(settings.normalized_path.read_bytes()).hexdigest()
    built_at = datetime(2026, 7, 16, 3, 4, tzinfo=UTC)

    first = calculate_corpus_checksum(settings.normalized_path)
    second = make_index_metadata(settings, len(records), built_at=built_at)

    assert first == expected
    assert second == IndexMetadata(
        collection="customs_legislation",
        dense_model="sentence-transformers/all-MiniLM-L6-v2",
        sparse_model="Qdrant/bm25",
        corpus_checksum=expected,
        record_count=2,
        built_at=built_at,
    )


def test_build_replaces_alias_only_after_verified_points_and_then_deletes_old(
    settings: Settings, records: list[ProvisionRecord]
) -> None:
    _write_records(settings.normalized_path, records)
    backend = FakeBackend()
    embedder = FakeEmbedder()
    store = QdrantHybridStore(
        settings,
        embedder=embedder,
        backend=backend,
        generation_factory=lambda _alias: "customs_legislation__next",
    )
    metadata = make_index_metadata(
        settings, len(records), built_at=datetime(2026, 7, 16, tzinfo=UTC)
    )

    store.build(records, metadata)

    assert embedder.document_calls == [
        [record.text for record in sorted(records, key=lambda item: item.chunk_id)]
    ]
    assert backend.active_collection == "customs_legislation__next"
    assert "customs_legislation__old" not in backend.collections
    assert backend.events.index("count:customs_legislation__next") < backend.events.index(
        "alias:customs_legislation__next"
    )
    assert backend.events.index("alias:customs_legislation__next") < backend.events.index(
        "delete:customs_legislation__old"
    )
    persisted = IndexMetadata.model_validate_json(
        settings.index_metadata_path.read_text(encoding="utf-8")
    )
    assert persisted == metadata
    point_payloads = [
        point.payload  # type: ignore[attr-defined]
        for point in backend.collections["customs_legislation__next"]
    ]
    assert [payload["chunk_id"] for payload in point_payloads] == sorted(
        record.chunk_id for record in records
    )
    assert all("text" in payload for payload in point_payloads)


@pytest.mark.parametrize("failure", [RuntimeError("model unavailable")])
def test_embedding_failure_preserves_prior_alias_and_metadata_byte_for_byte(
    settings: Settings,
    records: list[ProvisionRecord],
    failure: Exception,
) -> None:
    _write_records(settings.normalized_path, records)
    settings.index_metadata_path.parent.mkdir(parents=True)
    previous = b'{"prior":"metadata"}\n'
    settings.index_metadata_path.write_bytes(previous)
    backend = FakeBackend()
    store = QdrantHybridStore(
        settings,
        embedder=FakeEmbedder(failure=failure),
        backend=backend,
        generation_factory=lambda _alias: "customs_legislation__next",
    )
    metadata = make_index_metadata(settings, len(records))

    with pytest.raises(RuntimeError, match="model unavailable"):
        store.build(records, metadata)

    assert backend.active_collection == "customs_legislation__old"
    assert settings.index_metadata_path.read_bytes() == previous
    assert not any(event.startswith("create:") for event in backend.events)


@pytest.mark.parametrize("operation", ["create", "upsert", "count", "alias"])
def test_backend_build_failure_preserves_prior_alias_and_metadata(
    settings: Settings,
    records: list[ProvisionRecord],
    operation: str,
) -> None:
    _write_records(settings.normalized_path, records)
    settings.index_metadata_path.parent.mkdir(parents=True)
    previous = b"prior metadata\n"
    settings.index_metadata_path.write_bytes(previous)
    backend = FakeBackend(fail_operation=operation)
    store = QdrantHybridStore(
        settings,
        embedder=FakeEmbedder(),
        backend=backend,
        generation_factory=lambda _alias: "customs_legislation__next",
    )

    with pytest.raises(RuntimeError, match="injected"):
        store.build(records, make_index_metadata(settings, len(records)))

    assert backend.active_collection == "customs_legislation__old"
    assert settings.index_metadata_path.read_bytes() == previous
    assert "customs_legislation__next" not in backend.collections


def test_point_count_mismatch_never_activates_replacement(
    settings: Settings, records: list[ProvisionRecord]
) -> None:
    _write_records(settings.normalized_path, records)
    settings.index_metadata_path.parent.mkdir(parents=True)
    previous = b"prior\n"
    settings.index_metadata_path.write_bytes(previous)
    backend = FakeBackend(count_override=1)
    store = QdrantHybridStore(
        settings,
        embedder=FakeEmbedder(),
        backend=backend,
        generation_factory=lambda _alias: "customs_legislation__next",
    )

    with pytest.raises(RuntimeError, match="point count"):
        store.build(records, make_index_metadata(settings, len(records)))

    assert backend.active_collection == "customs_legislation__old"
    assert settings.index_metadata_path.read_bytes() == previous
    assert "customs_legislation__next" not in backend.collections


def test_metadata_publish_failure_rolls_alias_back(
    settings: Settings, records: list[ProvisionRecord]
) -> None:
    _write_records(settings.normalized_path, records)
    settings.index_metadata_path.parent.mkdir(parents=True)
    previous = b"prior\n"
    settings.index_metadata_path.write_bytes(previous)
    backend = FakeBackend()

    def fail_publish(_path: Path, _payload: bytes) -> None:
        raise OSError("injected metadata failure")

    store = QdrantHybridStore(
        settings,
        embedder=FakeEmbedder(),
        backend=backend,
        generation_factory=lambda _alias: "customs_legislation__next",
        metadata_writer=fail_publish,
    )

    with pytest.raises(OSError, match="metadata failure"):
        store.build(records, make_index_metadata(settings, len(records)))

    assert backend.active_collection == "customs_legislation__old"
    assert settings.index_metadata_path.read_bytes() == previous
    assert "customs_legislation__next" not in backend.collections


def test_metadata_publish_failure_after_replace_restores_prior_bytes(
    settings: Settings, records: list[ProvisionRecord]
) -> None:
    _write_records(settings.normalized_path, records)
    settings.index_metadata_path.parent.mkdir(parents=True)
    previous = b'{"prior":"metadata"}\n'
    settings.index_metadata_path.write_bytes(previous)
    backend = FakeBackend()

    def replace_then_fail(path: Path, payload: bytes) -> None:
        path.write_bytes(payload)
        raise OSError("injected post-replace failure")

    store = QdrantHybridStore(
        settings,
        embedder=FakeEmbedder(),
        backend=backend,
        generation_factory=lambda _alias: "customs_legislation__next",
        metadata_writer=replace_then_fail,
    )

    with pytest.raises(OSError, match="post-replace"):
        store.build(records, make_index_metadata(settings, len(records)))

    assert backend.active_collection == "customs_legislation__old"
    assert settings.index_metadata_path.read_bytes() == previous
    assert "customs_legislation__next" not in backend.collections


def test_live_owner_marker_rejects_build_with_actionable_command(
    settings: Settings, records: list[ProvisionRecord]
) -> None:
    _write_records(settings.normalized_path, records)
    backend = FakeBackend()
    store = QdrantHybridStore(settings, embedder=FakeEmbedder(), backend=backend)
    store.owner_marker_path.parent.mkdir(parents=True)
    store.owner_marker_path.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "started_at": "2026-07-16T00:00:00+00:00",
                "role": "server",
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(IndexOwnershipError) as raised:
        store.build(records, make_index_metadata(settings, len(records)))

    assert "uv run customs-rag serve" in str(raised.value)
    assert "uv run customs-rag index" in str(raised.value)
    assert not any(event.startswith("create:") for event in backend.events)


def test_stale_owner_marker_is_replaced_for_build(
    settings: Settings, records: list[ProvisionRecord]
) -> None:
    _write_records(settings.normalized_path, records)
    backend = FakeBackend(active_collection=None)
    store = QdrantHybridStore(
        settings,
        embedder=FakeEmbedder(),
        backend=backend,
        pid_alive=lambda _pid: False,
        generation_factory=lambda _alias: "customs_legislation__next",
    )
    store.owner_marker_path.parent.mkdir(parents=True)
    store.owner_marker_path.write_text(
        '{"pid":123,"started_at":"old","role":"server"}', encoding="utf-8"
    )

    store.build(records, make_index_metadata(settings, len(records)))

    assert not store.owner_marker_path.exists()
    assert backend.active_collection == "customs_legislation__next"


def test_search_rejects_stale_checksum_before_embedding_or_qdrant(
    settings: Settings, records: list[ProvisionRecord]
) -> None:
    _write_records(settings.normalized_path, records)
    backend = FakeBackend(active_collection="customs_legislation__active")
    embedder = FakeEmbedder()
    store = QdrantHybridStore(settings, embedder=embedder, backend=backend)
    metadata = make_index_metadata(settings, len(records)).model_copy(
        update={"corpus_checksum": "sha256:" + "0" * 64}
    )
    settings.index_metadata_path.parent.mkdir(parents=True)
    settings.index_metadata_path.write_text(metadata.model_dump_json(), encoding="utf-8")

    with pytest.raises(StaleIndexError, match="checksum"):
        store.search("authority", SearchFilters(), limit=8)

    assert embedder.query_calls == []
    assert not any(event.startswith("query:") for event in backend.events)


def test_search_passes_title_date_and_operative_filters_to_backend(
    settings: Settings, records: list[ProvisionRecord]
) -> None:
    _write_records(settings.normalized_path, records)
    backend = FakeBackend(active_collection="customs_legislation__active")
    store = QdrantHybridStore(settings, embedder=FakeEmbedder(), backend=backend)
    metadata = make_index_metadata(settings, len(records))
    settings.index_metadata_path.parent.mkdir(parents=True)
    settings.index_metadata_path.write_text(metadata.model_dump_json(), encoding="utf-8")

    result = store.search(
        "authority",
        SearchFilters(
            title_ids=["C1901A00006", "F2015L00324"],
            as_of=date(2026, 3, 28),
            operative_only=True,
        ),
        limit=12,
    )

    dumped = backend.last_filter.model_dump()  # type: ignore[union-attr]
    serialized = json.dumps(dumped)
    assert "title_id" in serialized
    assert "C1901A00006" in serialized
    assert "_effective_from_ordinal" in serialized
    assert str(date(2026, 3, 28).toordinal()) in serialized
    assert "operative" in serialized
    assert result == [RankedChunk("C1901A00006:71aaai:v1:c1", 0.9)]


@pytest.mark.parametrize(
    ("query", "limit", "message"),
    [("   ", 8, "query"), ("authority", 0, "limit")],
)
def test_search_validates_query_and_limit(
    settings: Settings,
    query: str,
    limit: int,
    message: str,
) -> None:
    store = QdrantHybridStore(settings, embedder=FakeEmbedder(), backend=FakeBackend())

    with pytest.raises(ValueError, match=message):
        store.search(query, SearchFilters(), limit)


def test_build_rejects_metadata_or_records_not_matching_normalized_artifact(
    settings: Settings, records: list[ProvisionRecord]
) -> None:
    _write_records(settings.normalized_path, records)
    backend = FakeBackend()
    store = QdrantHybridStore(settings, embedder=FakeEmbedder(), backend=backend)
    wrong_metadata = make_index_metadata(settings, len(records)).model_copy(
        update={"dense_model": "wrong-model"}
    )

    with pytest.raises(StaleIndexError, match="dense model"):
        store.build(records, wrong_metadata)

    with pytest.raises(StaleIndexError, match="normalized artifact"):
        store.build(records[:-1], make_index_metadata(settings, len(records) - 1))

    assert not any(event.startswith("create:") for event in backend.events)


def test_real_embedded_qdrant_applies_inclusive_filters_without_model_download(
    settings: Settings,
) -> None:
    as_of = date(2026, 7, 1)
    records = [
        _record(title_id="A", provision="1", text="match current", effective_from=as_of),
        _record(
            title_id="A",
            provision="2",
            text="match expired",
            effective_from=date(2026, 6, 1),
            effective_to=date(2026, 6, 30),
        ),
        _record(title_id="B", provision="3", text="match other title", effective_from=as_of),
        _record(
            title_id="A",
            provision="4",
            text="match non operative",
            effective_from=as_of,
            operative=False,
        ),
    ]
    _write_records(settings.normalized_path, records)
    store = QdrantHybridStore(
        settings,
        embedder=ConstantEmbedder(),
        generation_factory=lambda _alias: "customs_legislation__test",
    )
    store.build(records, make_index_metadata(settings, len(records)))

    hits = store.search(
        "match",
        SearchFilters(title_ids=["A"], as_of=as_of, operative_only=True),
        limit=10,
    )
    store.close()

    assert [hit.chunk_id for hit in hits] == ["A:1:v1:c1"]


def test_real_embedded_qdrant_combines_current_and_effective_date_scopes(
    settings: Settings,
) -> None:
    commencement = date(2026, 7, 1)
    customs_title = "C1901A00006"
    tariff_title = "C2004A04997"
    amendment_title = "C2026A00059"
    records = [
        _record(
            title_id=customs_title,
            provision="1",
            text="petrol authority currently in force",
            effective_from=date(2026, 6, 1),
        ),
        _record(
            title_id=customs_title,
            provision="2",
            text="petrol authority no longer in force",
            effective_from=date(2026, 4, 1),
            effective_to=date(2026, 6, 30),
        ),
        _record(
            title_id=tariff_title,
            provision="3",
            text="petrol duty in compilation C98",
            effective_from=date(2026, 4, 1),
            effective_to=date(2026, 6, 30),
        ),
        _record(
            title_id=amendment_title,
            provision="4",
            text="petrol duty amendment",
            effective_from=commencement,
            instrument_kind="amending_act",
        ),
    ]
    _write_records(settings.normalized_path, records)
    store = QdrantHybridStore(
        settings,
        embedder=ConstantEmbedder(),
        generation_factory=lambda _alias: "customs_legislation__overlay-test",
    )
    store.build(records, make_index_metadata(settings, len(records)))

    hits = store.search(
        "petrol duty",
        SearchFilters(
            title_ids=[customs_title, tariff_title],
            as_of=commencement,
            effective_date_scopes=(
                EffectiveDateScope((tariff_title,), date(2026, 6, 30)),
                EffectiveDateScope((amendment_title,), commencement),
            ),
        ),
        limit=10,
    )
    store.close()

    assert {hit.chunk_id for hit in hits} == {
        f"{customs_title}:1:v1:c1",
        f"{tariff_title}:3:v1:c1",
        f"{amendment_title}:4:v1:c1",
    }


class FakeStore:
    def build(self, records: Sequence[ProvisionRecord], metadata: IndexMetadata) -> None:
        del records, metadata

    def search(self, query: str, filters: SearchFilters, limit: int) -> list[RankedChunk]:
        del query, filters, limit
        return []


class ConstantEmbedder:
    def embed_documents(self, texts: Sequence[str]) -> list[HybridEmbedding]:
        return [HybridEmbedding([1.0, 0.0], [101], [1.0]) for _ in texts]

    def embed_query(self, text: str) -> HybridEmbedding:
        del text
        return HybridEmbedding([1.0, 0.0], [101], [1.0])


def _embedding(text: str) -> HybridEmbedding:
    seed = float(sum(text.encode("utf-8")) % 97 + 1)
    return HybridEmbedding([seed, 1.0], [int(seed)], [1.0])


def _record(
    *,
    title_id: str,
    provision: str,
    text: str,
    effective_from: date = date(2026, 3, 28),
    effective_to: date | None = None,
    operative: bool = True,
    instrument_kind: str = "act",
) -> ProvisionRecord:
    return ProvisionRecord.from_text(
        title=f"Instrument {title_id}",
        title_id=title_id,
        register_id=f"{title_id}-REGISTER",
        volume=1,
        provision=provision,
        heading="Heading",
        source_text=text,
        source_docx=f"corpus/raw/{title_id}.docx",
        source_pdf=f"corpus/raw/{title_id}.pdf",
        source_url="https://www.legislation.gov.au/",
        effective_from=effective_from,
        effective_to=effective_to,
        operative=operative,
        instrument_kind=instrument_kind,  # type: ignore[arg-type]
    )


def _write_records(path: Path, records: Sequence[ProvisionRecord]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(records, key=lambda record: record.chunk_id)
    path.write_text(
        "".join(f"{record.model_dump_json()}\n" for record in ordered),
        encoding="utf-8",
    )
