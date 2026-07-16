"""Repository-relative runtime configuration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Self


@dataclass(frozen=True)
class Settings:
    root: Path
    manifest_path: Path
    normalized_path: Path
    alignment_path: Path
    report_path: Path
    qdrant_path: Path
    index_metadata_path: Path
    database_path: Path
    frontend_dist_path: Path
    answer_schema_path: Path
    collection_name: str = "customs_legislation"
    dense_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    sparse_model: str = "Qdrant/bm25"
    context_limit: int = 40_000
    codex_concurrency: int = 2

    @classmethod
    def from_root(cls, root: Path) -> Self:
        resolved = root.resolve()
        return cls(
            root=resolved,
            manifest_path=resolved / "corpus/manifest.json",
            normalized_path=resolved / "corpus/normalized/provisions.jsonl",
            alignment_path=resolved / "corpus/normalized/pdf-alignment.jsonl",
            report_path=resolved / "corpus/normalized/ingestion-report.json",
            qdrant_path=resolved / ".customs-rag/qdrant",
            index_metadata_path=resolved / ".customs-rag/index-metadata.json",
            database_path=resolved / ".customs-rag/app.db",
            frontend_dist_path=resolved / "frontend/dist",
            answer_schema_path=resolved / "src/customs_rag/resources/answer.schema.json",
        )
