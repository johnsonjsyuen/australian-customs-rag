from datetime import date
from pathlib import Path

import pytest

from customs_rag.models import ProvisionRecord
from customs_rag.settings import Settings


def test_record_id_text_dates_and_round_trip() -> None:
    record = ProvisionRecord.from_text(
        title="Customs Act 1901",
        title_id="C1901A00006",
        register_id="C2026C00161",
        volume=1,
        provision="71AAAI",
        heading="Authority to deal",
        source_text="The Collector may grant an authority to deal with the goods.",
        effective_from=date(2026, 3, 28),
    )

    assert record.chunk_id == "C1901A00006:71aaai:v1:c1"
    assert record.text.startswith("Customs Act 1901 — section 71AAAI")
    assert record.applies_on(date(2026, 3, 28))
    assert ProvisionRecord.model_validate_json(record.model_dump_json()) == record


def test_record_date_range_is_inclusive() -> None:
    record = ProvisionRecord.from_text(
        title="Customs Act 1901",
        title_id="C1901A00006",
        register_id="C2026C00161",
        volume=1,
        provision="1",
        heading="Short title",
        source_text="This Act may be cited as the Customs Act 1901.",
        effective_from=date(2026, 3, 28),
        effective_to=date(2026, 4, 1),
    )

    assert record.applies_on(date(2026, 3, 28))
    assert record.applies_on(date(2026, 4, 1))
    assert not record.applies_on(date(2026, 3, 27))
    assert not record.applies_on(date(2026, 4, 2))


def test_record_rejects_inverted_dates() -> None:
    with pytest.raises(ValueError, match="effective_to"):
        ProvisionRecord.from_text(
            title="Customs Act 1901",
            title_id="C1901A00006",
            register_id="C2026C00161",
            volume=1,
            provision="1",
            heading="Short title",
            source_text="Text",
            effective_from=date(2026, 3, 28),
            effective_to=date(2026, 3, 27),
        )


def test_settings_are_resolved_from_root(tmp_path: Path) -> None:
    unresolved_root = tmp_path / "nested" / ".."
    root = unresolved_root.resolve()

    settings = Settings.from_root(unresolved_root)

    assert settings.root == root
    assert settings.manifest_path == root / "corpus/manifest.json"
    assert settings.normalized_path == root / "corpus/normalized/provisions.jsonl"
    assert settings.alignment_path == root / "corpus/normalized/pdf-alignment.jsonl"
    assert settings.report_path == root / "corpus/normalized/ingestion-report.json"
    assert settings.qdrant_path == root / ".customs-rag/qdrant"
    assert settings.index_metadata_path == root / ".customs-rag/index-metadata.json"
    assert settings.database_path == root / ".customs-rag/app.db"
    assert settings.frontend_dist_path == root / "frontend/dist"
    assert settings.answer_schema_path == root / "src/customs_rag/resources/answer.schema.json"
    assert settings.collection_name == "customs_legislation"
    assert settings.dense_model == "sentence-transformers/all-MiniLM-L6-v2"
    assert settings.sparse_model == "Qdrant/bm25"
    assert settings.context_limit == 40_000
    assert settings.codex_concurrency == 2
