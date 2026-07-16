"""Disposable hybrid Qdrant index with safe generation replacement.

The normalized JSONL remains the source of truth.  This module deliberately
keeps embeddings and Qdrant behind small injectable boundaries so tests and
callers can exercise index lifecycle rules without downloading model weights.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime
from importlib import import_module
from pathlib import Path
from typing import Protocol, cast, runtime_checkable
from uuid import UUID, uuid4, uuid5

from pydantic import ValidationError

from customs_rag.models import IndexMetadata, ProvisionRecord
from customs_rag.settings import Settings


class StaleIndexError(RuntimeError):
    """Raised when index metadata does not describe the normalized corpus."""


class IndexOwnershipError(RuntimeError):
    """Raised when another live process owns the embedded Qdrant directory."""


@dataclass(frozen=True)
class EffectiveDateScope:
    """An additional title/date branch ORed with the primary search scope."""

    title_ids: tuple[str, ...]
    as_of: date

    def __post_init__(self) -> None:
        if not any(title_id.strip() for title_id in self.title_ids):
            raise ValueError("effective date scope title_ids must not be empty")


@dataclass(frozen=True)
class SearchFilters:
    title_ids: list[str] | None = None
    as_of: date | None = None
    operative_only: bool = True
    effective_date_scopes: tuple[EffectiveDateScope, ...] = ()


@dataclass(frozen=True)
class RankedChunk:
    chunk_id: str
    score: float


@runtime_checkable
class HybridStore(Protocol):
    def build(self, records: Sequence[ProvisionRecord], metadata: IndexMetadata) -> None: ...

    def search(self, query: str, filters: SearchFilters, limit: int) -> list[RankedChunk]: ...


@dataclass(frozen=True)
class HybridEmbedding:
    """One dense and one sparse representation of the same text."""

    dense: list[float]
    sparse_indices: list[int]
    sparse_values: list[float]


class HybridEmbedder(Protocol):
    def embed_documents(self, texts: Sequence[str]) -> list[HybridEmbedding]: ...

    def embed_query(self, text: str) -> HybridEmbedding: ...


@dataclass(frozen=True)
class _VectorPoint:
    point_id: UUID
    dense: list[float]
    sparse_indices: list[int]
    sparse_values: list[float]
    payload: dict[str, object]


class _Backend(Protocol):
    def create_collection(self, collection: str, dense_size: int) -> None: ...

    def upsert(self, collection: str, points: Sequence[_VectorPoint]) -> None: ...

    def count(self, collection: str) -> int: ...

    def alias_target(self, alias: str) -> str | None: ...

    def switch_alias(self, alias: str, collection: str | None) -> None: ...

    def delete_collection(self, collection: str) -> None: ...

    def query(
        self,
        collection: str,
        embedding: HybridEmbedding,
        query_filter: object | None,
        limit: int,
    ) -> list[RankedChunk]: ...

    def close(self) -> None: ...


class _ArrayLike(Protocol):
    def tolist(self) -> object: ...


class _SparseEmbeddingResult(Protocol):
    indices: object
    values: object


class _DenseEmbeddingModel(Protocol):
    def embed(self, documents: Sequence[str]) -> Iterable[_ArrayLike]: ...

    def query_embed(self, query: str) -> Iterable[_ArrayLike]: ...


class _SparseEmbeddingModel(Protocol):
    def embed(self, documents: Sequence[str]) -> Iterable[_SparseEmbeddingResult]: ...

    def query_embed(self, query: str) -> Iterable[_SparseEmbeddingResult]: ...


class _QdrantModel(Protocol):
    def model_dump(self) -> dict[str, object]: ...


class _QdrantAlias(Protocol):
    alias_name: str
    collection_name: str


class _QdrantAliases(Protocol):
    aliases: list[_QdrantAlias]


class _QdrantCount(Protocol):
    count: int


class _QdrantScoredPoint(Protocol):
    id: str | int | UUID
    score: float
    payload: dict[str, object] | None


class _QdrantQueryResponse(Protocol):
    points: list[_QdrantScoredPoint]


class _QdrantClient(Protocol):
    def create_collection(
        self,
        *,
        collection_name: str,
        vectors_config: dict[str, object],
        sparse_vectors_config: dict[str, object],
    ) -> bool: ...

    def upsert(
        self,
        *,
        collection_name: str,
        points: Sequence[object],
        wait: bool,
    ) -> object: ...

    def count(self, *, collection_name: str, exact: bool) -> _QdrantCount: ...

    def get_aliases(self) -> _QdrantAliases: ...

    def update_collection_aliases(self, *, change_aliases_operations: Sequence[object]) -> bool: ...

    def delete_collection(self, *, collection_name: str) -> bool: ...

    def query_points(
        self,
        *,
        collection_name: str,
        prefetch: Sequence[object],
        query: object,
        query_filter: object | None,
        limit: int,
        with_payload: Sequence[str],
        with_vectors: bool,
    ) -> _QdrantQueryResponse: ...

    def close(self) -> None: ...


class _FastEmbedHybridEmbedder:
    """Lazy FastEmbed adapter used by the production store."""

    def __init__(self, dense_model: str, sparse_model: str) -> None:
        self._dense_model_name = dense_model
        self._sparse_model_name = sparse_model
        self._dense_model: _DenseEmbeddingModel | None = None
        self._sparse_model: _SparseEmbeddingModel | None = None

    def embed_documents(self, texts: Sequence[str]) -> list[HybridEmbedding]:
        dense = list(self._dense().embed(texts))
        sparse = list(self._sparse().embed(texts))
        return self._combine(dense, sparse, len(texts))

    def embed_query(self, text: str) -> HybridEmbedding:
        dense = list(self._dense().query_embed(text))
        sparse = list(self._sparse().query_embed(text))
        combined = self._combine(dense, sparse, 1)
        return combined[0]

    def _dense(self) -> _DenseEmbeddingModel:
        if self._dense_model is None:
            factory = cast(
                Callable[[str], _DenseEmbeddingModel],
                _import_attribute("fastembed", "TextEmbedding"),
            )
            self._dense_model = factory(self._dense_model_name)
        return self._dense_model

    def _sparse(self) -> _SparseEmbeddingModel:
        if self._sparse_model is None:
            factory = cast(
                Callable[[str], _SparseEmbeddingModel],
                _import_attribute("fastembed", "SparseTextEmbedding"),
            )
            self._sparse_model = factory(self._sparse_model_name)
        return self._sparse_model

    @staticmethod
    def _combine(
        dense: Sequence[_ArrayLike],
        sparse: Sequence[_SparseEmbeddingResult],
        expected: int,
    ) -> list[HybridEmbedding]:
        if len(dense) != expected or len(sparse) != expected:
            raise RuntimeError(
                "embedding model returned an unexpected result count: "
                f"dense={len(dense)}, sparse={len(sparse)}, expected={expected}"
            )
        result: list[HybridEmbedding] = []
        for dense_item, sparse_item in zip(dense, sparse, strict=True):
            result.append(
                HybridEmbedding(
                    dense=_numeric_list(dense_item, "dense embedding"),
                    sparse_indices=_integer_list(sparse_item.indices, "sparse indices"),
                    sparse_values=_numeric_list(sparse_item.values, "sparse embedding"),
                )
            )
        return result


class _LocalQdrantBackend:
    """Thin wrapper around the installed qdrant-client embedded API."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        factory = cast(
            Callable[..., _QdrantClient],
            _import_attribute("qdrant_client", "QdrantClient"),
        )
        self._client = factory(path=str(path))

    def create_collection(self, collection: str, dense_size: int) -> None:
        self._client.create_collection(
            collection_name=collection,
            vectors_config={
                "dense": _qmodel(
                    "VectorParams",
                    size=dense_size,
                    distance=_qenum("Distance", "COSINE"),
                )
            },
            sparse_vectors_config={
                "bm25": _qmodel("SparseVectorParams", modifier=_qenum("Modifier", "IDF"))
            },
        )

    def upsert(self, collection: str, points: Sequence[_VectorPoint]) -> None:
        batch_size = 256
        for offset in range(0, len(points), batch_size):
            batch = points[offset : offset + batch_size]
            self._client.upsert(
                collection_name=collection,
                points=[
                    _qmodel(
                        "PointStruct",
                        id=point.point_id,
                        vector={
                            "dense": point.dense,
                            "bm25": _qmodel(
                                "SparseVector",
                                indices=point.sparse_indices,
                                values=point.sparse_values,
                            ),
                        },
                        payload=point.payload,
                    )
                    for point in batch
                ],
                wait=True,
            )

    def count(self, collection: str) -> int:
        return self._client.count(collection_name=collection, exact=True).count

    def alias_target(self, alias: str) -> str | None:
        matches = [
            item.collection_name
            for item in self._client.get_aliases().aliases
            if item.alias_name == alias
        ]
        if len(matches) > 1:
            raise RuntimeError(f"Qdrant alias {alias!r} has multiple targets")
        return matches[0] if matches else None

    def switch_alias(self, alias: str, collection: str | None) -> None:
        operations: list[object] = []
        if self.alias_target(alias) is not None:
            operations.append(
                _qmodel(
                    "DeleteAliasOperation",
                    delete_alias=_qmodel("DeleteAlias", alias_name=alias),
                )
            )
        if collection is not None:
            operations.append(
                _qmodel(
                    "CreateAliasOperation",
                    create_alias=_qmodel(
                        "CreateAlias", alias_name=alias, collection_name=collection
                    ),
                )
            )
        if operations:
            self._client.update_collection_aliases(change_aliases_operations=operations)

    def delete_collection(self, collection: str) -> None:
        self._client.delete_collection(collection_name=collection)

    def query(
        self,
        collection: str,
        embedding: HybridEmbedding,
        query_filter: object | None,
        limit: int,
    ) -> list[RankedChunk]:
        response = self._client.query_points(
            collection_name=collection,
            prefetch=[
                _qmodel(
                    "Prefetch",
                    query=embedding.dense,
                    using="dense",
                    filter=query_filter,
                    limit=limit,
                ),
                _qmodel(
                    "Prefetch",
                    query=_qmodel(
                        "SparseVector",
                        indices=embedding.sparse_indices,
                        values=embedding.sparse_values,
                    ),
                    using="bm25",
                    filter=query_filter,
                    limit=limit,
                ),
            ],
            query=_qmodel("FusionQuery", fusion=_qenum("Fusion", "RRF")),
            query_filter=query_filter,
            limit=limit,
            with_payload=["chunk_id"],
            with_vectors=False,
        )
        return [_ranked_result(point) for point in response.points]

    def close(self) -> None:
        self._client.close()


BackendFactory = Callable[[Path], _Backend]
GenerationFactory = Callable[[str], str]
MetadataWriter = Callable[[Path, bytes], None]
PidAlive = Callable[[int], bool]


class QdrantHybridStore:
    """Embedded Qdrant hybrid store with transactional generation activation."""

    def __init__(
        self,
        settings: Settings,
        *,
        embedder: HybridEmbedder | None = None,
        backend: _Backend | None = None,
        backend_factory: BackendFactory | None = None,
        generation_factory: GenerationFactory | None = None,
        metadata_writer: MetadataWriter | None = None,
        pid_alive: PidAlive | None = None,
        pid: int | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(settings, Settings):
            raise TypeError("settings must be a Settings instance")
        if backend is not None and backend_factory is not None:
            raise ValueError("pass backend or backend_factory, not both")
        self.settings = settings
        self._embedder = embedder or _FastEmbedHybridEmbedder(
            settings.dense_model, settings.sparse_model
        )
        self._backend = backend
        self._backend_factory = backend_factory or _LocalQdrantBackend
        self._generation_factory = generation_factory or _new_generation_name
        self._metadata_writer = metadata_writer or _atomic_write
        self._pid_alive = pid_alive or _pid_is_alive
        self._pid = pid if pid is not None else os.getpid()
        self._clock = clock or (lambda: datetime.now(UTC))

    @property
    def owner_marker_path(self) -> Path:
        return self.settings.qdrant_path.with_name(f"{self.settings.qdrant_path.name}.owner.json")

    def claim_owner(self, role: str = "server") -> AbstractContextManager[None]:
        """Claim exclusive embedded-directory ownership for a server lifetime."""

        return _OwnerLease(
            self.owner_marker_path,
            role=role,
            pid=self._pid,
            started_at=self._clock(),
            pid_alive=self._pid_alive,
        )

    def build(self, records: Sequence[ProvisionRecord], metadata: IndexMetadata) -> None:
        ordered = sorted(records, key=lambda record: record.chunk_id)
        self._validate_build_inputs(ordered, metadata)
        with self.claim_owner("index-build"):
            self._build_owned(ordered, metadata)

    def search(self, query: str, filters: SearchFilters, limit: int) -> list[RankedChunk]:
        if not query.strip():
            raise ValueError("query must not be empty")
        if limit < 1:
            raise ValueError("limit must be at least 1")
        self._reject_foreign_live_owner()
        metadata = self._load_and_validate_metadata()
        backend = self._get_backend()
        active = backend.alias_target(metadata.collection)
        if active is None:
            raise StaleIndexError(
                f"index alias {metadata.collection!r} is missing; run `uv run customs-rag index`"
            )
        embedding = self._embedder.embed_query(query.strip())
        _validate_embedding(embedding)
        return backend.query(
            metadata.collection,
            embedding,
            _qdrant_filter(filters),
            limit,
        )

    def close(self) -> None:
        if self._backend is not None:
            self._backend.close()
            self._backend = None

    def _build_owned(self, records: Sequence[ProvisionRecord], metadata: IndexMetadata) -> None:
        embeddings = self._embedder.embed_documents([record.text for record in records])
        if len(embeddings) != len(records):
            raise RuntimeError(
                "embedding model returned an unexpected result count: "
                f"{len(embeddings)} != {len(records)}"
            )
        if not embeddings:
            raise RuntimeError("cannot build an index with no records")
        for embedding in embeddings:
            _validate_embedding(embedding)
        dense_sizes = {len(embedding.dense) for embedding in embeddings}
        if len(dense_sizes) != 1:
            raise RuntimeError("dense embedding dimensions are inconsistent")
        dense_size = dense_sizes.pop()
        points = [
            _point_for(record, embedding)
            for record, embedding in zip(records, embeddings, strict=True)
        ]

        backend = self._get_backend()
        alias = metadata.collection
        previous = backend.alias_target(alias)
        previous_metadata = _snapshot_file(self.settings.index_metadata_path)
        replacement = self._generation_factory(alias)
        if replacement in (alias, previous):
            raise RuntimeError("replacement collection name must be a new generation")
        created = False
        switched = False
        metadata_attempted = False
        try:
            backend.create_collection(replacement, dense_size)
            created = True
            backend.upsert(replacement, points)
            actual_count = backend.count(replacement)
            if actual_count != metadata.record_count:
                raise RuntimeError(
                    "replacement point count does not match metadata: "
                    f"{actual_count} != {metadata.record_count}"
                )
            backend.switch_alias(alias, replacement)
            switched = True
            payload = (metadata.model_dump_json(indent=2) + "\n").encode("utf-8")
            metadata_attempted = True
            self._metadata_writer(self.settings.index_metadata_path, payload)
        except BaseException as build_error:
            rollback_errors: list[BaseException] = []
            if switched:
                try:
                    backend.switch_alias(alias, previous)
                except BaseException as rollback_error:
                    rollback_errors.append(rollback_error)
            if metadata_attempted:
                try:
                    _restore_file(self.settings.index_metadata_path, previous_metadata)
                except BaseException as rollback_error:
                    rollback_errors.append(rollback_error)
            if created:
                with suppress(BaseException):
                    backend.delete_collection(replacement)
            if rollback_errors:
                raise RuntimeError(
                    "index activation failed and its prior alias or metadata could not be restored"
                ) from rollback_errors[0]
            raise build_error
        if previous is not None and previous != replacement:
            backend.delete_collection(previous)

    def _validate_build_inputs(
        self, records: Sequence[ProvisionRecord], metadata: IndexMetadata
    ) -> None:
        self._validate_metadata_fields(metadata)
        if metadata.record_count != len(records):
            raise StaleIndexError("index metadata record count does not match build records")
        actual_bytes = _read_normalized(self.settings.normalized_path)
        actual_checksum = _checksum_bytes(actual_bytes)
        if metadata.corpus_checksum != actual_checksum:
            raise StaleIndexError("index metadata checksum does not match normalized artifact")
        expected_bytes = _records_bytes(records)
        if expected_bytes != actual_bytes:
            raise StaleIndexError(
                "build records do not match the normalized artifact; rerun ingestion"
            )

    def _load_and_validate_metadata(self) -> IndexMetadata:
        try:
            raw = self.settings.index_metadata_path.read_text(encoding="utf-8")
            metadata = IndexMetadata.model_validate_json(raw)
        except (OSError, ValidationError, ValueError) as error:
            raise StaleIndexError(
                "index metadata is missing or invalid; run `uv run customs-rag index`"
            ) from error
        self._validate_metadata_fields(metadata)
        actual_bytes = _read_normalized(self.settings.normalized_path)
        if metadata.corpus_checksum != _checksum_bytes(actual_bytes):
            raise StaleIndexError(
                "index checksum is stale for the normalized corpus; run `uv run customs-rag index`"
            )
        record_count = sum(1 for line in actual_bytes.splitlines() if line.strip())
        if metadata.record_count != record_count:
            raise StaleIndexError(
                "index record count is stale for the normalized corpus; "
                "run `uv run customs-rag index`"
            )
        return metadata

    def _validate_metadata_fields(self, metadata: IndexMetadata) -> None:
        expected = {
            "collection": self.settings.collection_name,
            "dense model": self.settings.dense_model,
            "sparse model": self.settings.sparse_model,
        }
        actual = {
            "collection": metadata.collection,
            "dense model": metadata.dense_model,
            "sparse model": metadata.sparse_model,
        }
        for label, expected_value in expected.items():
            if actual[label] != expected_value:
                raise StaleIndexError(
                    f"index {label} does not match settings: "
                    f"{actual[label]!r} != {expected_value!r}"
                )

    def _get_backend(self) -> _Backend:
        if self._backend is None:
            self._backend = self._backend_factory(self.settings.qdrant_path)
        return self._backend

    def _reject_foreign_live_owner(self) -> None:
        owner = _read_owner(self.owner_marker_path)
        if owner is None:
            return
        owner_pid = owner.get("pid")
        if isinstance(owner_pid, int) and owner_pid != self._pid and self._pid_alive(owner_pid):
            raise _ownership_error(owner)


class _OwnerLease(AbstractContextManager[None]):
    def __init__(
        self,
        path: Path,
        *,
        role: str,
        pid: int,
        started_at: datetime,
        pid_alive: PidAlive,
    ) -> None:
        self._path = path
        self._pid_alive = pid_alive
        self._payload = (
            json.dumps(
                {
                    "pid": pid,
                    "started_at": started_at.astimezone(UTC).isoformat(),
                    "role": role,
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")

    def __enter__(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        for _attempt in range(3):
            if self._path.is_symlink():
                raise IndexOwnershipError(f"index owner marker must not be a symlink: {self._path}")
            try:
                with self._path.open("xb") as stream:
                    stream.write(self._payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                _fsync_directory(self._path.parent)
                return None
            except FileExistsError:
                owner = _read_owner(self._path)
                owner_pid = owner.get("pid") if owner is not None else None
                if isinstance(owner_pid, int) and self._pid_alive(owner_pid):
                    assert owner is not None
                    raise _ownership_error(owner) from None
                try:
                    self._path.unlink()
                except FileNotFoundError:
                    continue
        raise IndexOwnershipError(
            "could not claim the embedded index owner marker; retry `uv run customs-rag index`"
        )

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: object | None,
    ) -> None:
        del exc_type, exc_value, traceback
        try:
            if self._path.read_bytes() == self._payload:
                self._path.unlink()
                _fsync_directory(self._path.parent)
        except FileNotFoundError:
            return None


def calculate_corpus_checksum(path: Path) -> str:
    """Return the normalized-artifact checksum stored in index metadata."""

    return _checksum_bytes(path.read_bytes())


def make_index_metadata(
    settings: Settings,
    record_count: int,
    *,
    built_at: datetime | None = None,
) -> IndexMetadata:
    """Create metadata deterministically from settings and normalized bytes."""

    return IndexMetadata(
        collection=settings.collection_name,
        dense_model=settings.dense_model,
        sparse_model=settings.sparse_model,
        corpus_checksum=calculate_corpus_checksum(settings.normalized_path),
        record_count=record_count,
        built_at=built_at or datetime.now(UTC),
    )


def _point_for(record: ProvisionRecord, embedding: HybridEmbedding) -> _VectorPoint:
    payload = cast(dict[str, object], record.model_dump(mode="json"))
    payload["_effective_from_ordinal"] = record.effective_from.toordinal()
    if record.effective_to is not None:
        payload["_effective_to_ordinal"] = record.effective_to.toordinal()
    return _VectorPoint(
        point_id=uuid5(_POINT_NAMESPACE, record.chunk_id),
        dense=embedding.dense,
        sparse_indices=embedding.sparse_indices,
        sparse_values=embedding.sparse_values,
        payload=payload,
    )


def _qdrant_filter(filters: SearchFilters) -> _QdrantModel | None:
    if filters.effective_date_scopes and filters.as_of is None:
        raise ValueError("effective_date_scopes require a primary as_of date")
    must: list[object] = []
    if filters.operative_only:
        must.append(
            _qmodel(
                "FieldCondition",
                key="operative",
                match=_qmodel("MatchValue", value=True),
            )
        )
    primary_scope = _scope_conditions(filters.title_ids, filters.as_of)
    additional_scopes = [
        _scope_conditions(list(scope.title_ids), scope.as_of)
        for scope in filters.effective_date_scopes
    ]
    all_scopes = [primary_scope, *additional_scopes]
    if any(not scope for scope in all_scopes):
        pass
    elif len(all_scopes) == 1:
        must.extend(primary_scope)
    else:
        must.append(
            _qmodel(
                "Filter",
                should=[_qmodel("Filter", must=scope) for scope in all_scopes],
            )
        )
    return _qmodel("Filter", must=must) if must else None


def _scope_conditions(title_ids: list[str] | None, as_of: date | None) -> list[object]:
    conditions: list[object] = []
    if title_ids:
        normalized_title_ids = sorted(
            {title_id.strip() for title_id in title_ids if title_id.strip()}
        )
        if normalized_title_ids:
            conditions.append(
                _qmodel(
                    "FieldCondition",
                    key="title_id",
                    match=_qmodel("MatchAny", any=normalized_title_ids),
                )
            )
    if as_of is not None:
        ordinal = as_of.toordinal()
        conditions.extend(
            [
                _qmodel(
                    "FieldCondition",
                    key="_effective_from_ordinal",
                    range=_qmodel("Range", lte=ordinal),
                ),
                _qmodel(
                    "Filter",
                    should=[
                        _qmodel(
                            "FieldCondition",
                            key="_effective_to_ordinal",
                            range=_qmodel("Range", gte=ordinal),
                        ),
                        _qmodel(
                            "IsEmptyCondition",
                            is_empty=_qmodel("PayloadField", key="_effective_to_ordinal"),
                        ),
                    ],
                ),
            ]
        )
    return conditions


def _ranked_result(point: _QdrantScoredPoint) -> RankedChunk:
    payload = point.payload
    chunk_id = payload.get("chunk_id") if payload is not None else None
    if not isinstance(chunk_id, str) or not chunk_id:
        raise RuntimeError(f"Qdrant result {point.id!r} has no chunk_id payload")
    return RankedChunk(chunk_id=chunk_id, score=float(point.score))


def _validate_embedding(embedding: HybridEmbedding) -> None:
    if not embedding.dense:
        raise RuntimeError("dense embedding must not be empty")
    if len(embedding.sparse_indices) != len(embedding.sparse_values):
        raise RuntimeError("sparse embedding indices and values differ in length")
    if any(index < 0 for index in embedding.sparse_indices):
        raise RuntimeError("sparse embedding indices must not be negative")
    if not all(math.isfinite(value) for value in embedding.dense):
        raise RuntimeError("dense embedding contains a non-finite value")
    if not all(math.isfinite(value) for value in embedding.sparse_values):
        raise RuntimeError("sparse embedding contains a non-finite value")


def _numeric_list(value: object, label: str) -> list[float]:
    to_list = getattr(value, "tolist", None)
    raw = to_list() if callable(to_list) else value
    if not isinstance(raw, list):
        raise RuntimeError(f"{label} is not an array")
    return [float(item) for item in raw]


def _integer_list(value: object, label: str) -> list[int]:
    to_list = getattr(value, "tolist", None)
    raw = to_list() if callable(to_list) else value
    if not isinstance(raw, list):
        raise RuntimeError(f"{label} is not an array")
    return [int(item) for item in raw]


def _import_attribute(module_name: str, attribute: str) -> object:
    return cast(object, getattr(import_module(module_name), attribute))


def _qmodel(name: str, **values: object) -> _QdrantModel:
    factory = cast(
        Callable[..., _QdrantModel],
        _import_attribute("qdrant_client.models", name),
    )
    return factory(**values)


def _qenum(name: str, member: str) -> object:
    enum_type = _import_attribute("qdrant_client.models", name)
    return cast(object, getattr(enum_type, member))


def _read_normalized(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise StaleIndexError(
            f"normalized corpus is unavailable at {path}; run `uv run customs-rag ingest`"
        ) from error


def _records_bytes(records: Sequence[ProvisionRecord]) -> bytes:
    return "".join(f"{record.model_dump_json()}\n" for record in records).encode("utf-8")


def _checksum_bytes(payload: bytes) -> str:
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _snapshot_file(path: Path) -> tuple[bool, bytes]:
    try:
        return True, path.read_bytes()
    except FileNotFoundError:
        return False, b""


def _restore_file(path: Path, snapshot: tuple[bool, bytes]) -> None:
    existed, payload = snapshot
    if existed:
        _atomic_write(path, payload)
        return
    try:
        path.unlink()
    except FileNotFoundError:
        return
    _fsync_directory(path.parent)


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _new_generation_name(alias: str) -> str:
    return f"{alias}__{uuid4().hex}"


def _read_owner(path: Path) -> dict[str, object] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    return cast(dict[str, object], raw)


def _ownership_error(owner: dict[str, object]) -> IndexOwnershipError:
    return IndexOwnershipError(
        "embedded Qdrant is owned by a live "
        f"{owner.get('role', 'server')} process (PID {owner.get('pid')}, "
        f"started {owner.get('started_at', 'unknown')}); stop "
        "`uv run customs-rag serve`, then retry `uv run customs-rag index`"
    )


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


_POINT_NAMESPACE = UUID("d6b35fc5-7b61-4fa3-a426-bf5e2794c503")
