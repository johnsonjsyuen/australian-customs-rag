import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pymupdf
import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE

from customs_rag import ingest as ingest_module
from customs_rag.docx_parser import DocxParser
from customs_rag.ingest import IngestionError, ingest_manifest
from customs_rag.models import (
    IngestionReport,
    PdfAlignment,
    ProvisionRecord,
    SourceVersion,
)
from customs_rag.pdf_aligner import PdfAligner
from customs_rag.settings import Settings


@dataclass
class TmpCorpus:
    settings: Settings
    manifest: dict
    docx_relative: str
    pdf_relative: str
    docx_path: Path
    pdf_path: Path

    def write_manifest(self) -> None:
        self.settings.manifest_path.write_text(
            json.dumps(self.manifest), encoding="utf-8"
        )


def _add_style(document, name: str) -> None:
    if name not in {style.name for style in document.styles}:
        document.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)


@pytest.fixture
def tmp_corpus(tmp_path: Path) -> TmpCorpus:
    settings = Settings.from_root(tmp_path)
    settings.manifest_path.parent.mkdir(parents=True)
    docx_relative = "raw/example/example.docx"
    pdf_relative = "raw/example/example.pdf"
    docx_path = settings.manifest_path.parent / docx_relative
    pdf_path = settings.manifest_path.parent / pdf_relative
    docx_path.parent.mkdir(parents=True)

    document = Document()
    _add_style(document, "LongT")
    _add_style(document, "ActHead 5")
    document.add_paragraph("An Act relating to customs", style="LongT")
    document.add_paragraph("2 Second provision", style="ActHead 5")
    document.add_paragraph("The second provision has operative text.")
    document.add_paragraph("1 First provision", style="ActHead 5")
    document.add_paragraph("The first provision has operative text.")
    document.save(docx_path)

    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_textbox(
        pymupdf.Rect(72, 140, 520, 400),
        (
            "2 Second provision\nThe second provision has operative text.\n"
            "1 First provision\nThe first provision has operative text."
        ),
        fontsize=11,
    )
    pdf.set_toc([[1, "2 Second provision", 1], [1, "1 First provision", 1]])
    pdf.save(pdf_path)
    pdf.close()

    manifest = {
        "schema_version": 1,
        "publisher": "Australian Government, Federal Register of Legislation",
        "documents": [
            {
                "title": "Example Customs Act 2026",
                "title_id": "C2026A00999",
                "register_id": "C2026C00999",
                "compilation_number": "1",
                "compilation_date": "2026-07-01",
                "effective_from": "2026-07-01",
                "effective_to": None,
                "unincorporated_amendment_register_ids": ["C2026A00059"],
                "source_page": "https://www.legislation.gov.au/C2026A00999",
                "volumes": [
                    {
                        "volume": 1,
                        "contents": "Complete compilation",
                        "docx": docx_relative,
                        "pdf": pdf_relative,
                        "docx_url": "https://example.test/example.docx",
                        "pdf_url": "https://example.test/example.pdf",
                    }
                ],
            }
        ],
    }
    corpus = TmpCorpus(
        settings=settings,
        manifest=manifest,
        docx_relative=docx_relative,
        pdf_relative=pdf_relative,
        docx_path=docx_path,
        pdf_path=pdf_path,
    )
    corpus.write_manifest()
    return corpus


def _read_jsonl(path: Path, model_type):
    return [
        model_type.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]


def test_ingest_writes_sorted_records_alignments_and_checksums(
    tmp_corpus: TmpCorpus,
) -> None:
    report = ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())
    records = _read_jsonl(tmp_corpus.settings.normalized_path, ProvisionRecord)
    alignments = _read_jsonl(tmp_corpus.settings.alignment_path, PdfAlignment)
    saved_report = IngestionReport.model_validate_json(
        tmp_corpus.settings.report_path.read_text(encoding="utf-8")
    )

    assert [record.chunk_id for record in records] == sorted(
        record.chunk_id for record in records
    )
    assert {item.chunk_id for item in alignments} == {
        item.chunk_id for item in records
    }
    assert records[0].source_docx == f"corpus/{tmp_corpus.docx_relative}"
    assert records[0].source_pdf == f"corpus/{tmp_corpus.pdf_relative}"
    assert all(
        item.source_pdf == f"corpus/{tmp_corpus.pdf_relative}"
        for item in alignments
    )
    assert report.input_checksums[tmp_corpus.docx_relative].startswith("sha256:")
    assert report.input_checksums[tmp_corpus.pdf_relative].startswith("sha256:")
    assert report == saved_report
    assert report.source_count == 1
    assert report.record_count == 2
    assert report.alignment_count == 2
    assert records[0].unincorporated_amendment_register_ids == ["C2026A00059"]
    assert tmp_corpus.settings.normalized_path.parent.is_symlink()
    assert (
        tmp_corpus.settings.normalized_path.resolve().parent
        == tmp_corpus.settings.alignment_path.resolve().parent
        == tmp_corpus.settings.report_path.resolve().parent
    )


def test_ingest_rejects_missing_source_file(tmp_corpus: TmpCorpus) -> None:
    tmp_corpus.pdf_path.unlink()

    with pytest.raises(IngestionError, match="does not exist"):
        ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())


def test_ingest_rejects_malformed_manifest(tmp_corpus: TmpCorpus) -> None:
    tmp_corpus.settings.manifest_path.write_text("{", encoding="utf-8")

    with pytest.raises(IngestionError, match="manifest"):
        ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())


def test_ingest_rejects_manifest_path_traversal(tmp_corpus: TmpCorpus) -> None:
    tmp_corpus.manifest["documents"][0]["volumes"][0]["docx"] = "../outside.docx"
    tmp_corpus.write_manifest()

    with pytest.raises(IngestionError, match="outside corpus"):
        ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())


def test_ingest_rejects_corpus_with_no_operative_records(
    tmp_corpus: TmpCorpus,
) -> None:
    document = Document()
    _add_style(document, "ENotesHeading 1")
    _add_style(document, "ENotesHeading 2")
    document.add_paragraph("Endnotes", style="ENotesHeading 1")
    document.add_paragraph("Endnote 1—About the endnotes", style="ENotesHeading 2")
    document.add_paragraph("Compilation metadata only.")
    document.save(tmp_corpus.docx_path)

    with pytest.raises(IngestionError, match="operative"):
        ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())


def test_parser_failure_leaves_prior_artifacts_byte_identical(
    tmp_corpus: TmpCorpus,
) -> None:
    prior = {
        tmp_corpus.settings.normalized_path: b"prior records\n",
        tmp_corpus.settings.alignment_path: b"prior alignments\n",
        tmp_corpus.settings.report_path: b"prior report\n",
    }
    for path, payload in prior.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)

    class FailingParser:
        def parse(self, path: Path, source):
            raise RuntimeError(f"parser failed for {path} and {source.source_id}")

    with pytest.raises(RuntimeError, match="parser failed"):
        ingest_manifest(tmp_corpus.settings, FailingParser(), PdfAligner())

    assert {path: path.read_bytes() for path in prior} == prior


def test_commit_failure_restores_every_prior_artifact(
    tmp_corpus: TmpCorpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    prior = {
        tmp_corpus.settings.normalized_path: b"prior records\n",
        tmp_corpus.settings.alignment_path: b"prior alignments\n",
        tmp_corpus.settings.report_path: b"prior report\n",
    }
    for path, payload in prior.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)

    real_replace = ingest_module.os.replace
    failed = False

    def fail_during_commit(source: Path, destination: Path) -> None:
        nonlocal failed
        if not failed and Path(destination) == tmp_corpus.settings.normalized_path.parent:
            failed = True
            raise OSError("simulated commit failure")
        real_replace(source, destination)

    monkeypatch.setattr(ingest_module.os, "replace", fail_during_commit)

    with pytest.raises(OSError, match="simulated commit failure"):
        ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())

    assert {path: path.read_bytes() for path in prior} == prior


def test_keyboard_interrupt_during_commit_restores_prior_artifacts(
    tmp_corpus: TmpCorpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    prior = {
        tmp_corpus.settings.normalized_path: b"prior records\n",
        tmp_corpus.settings.alignment_path: b"prior alignments\n",
        tmp_corpus.settings.report_path: b"prior report\n",
    }
    for path, payload in prior.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)

    real_replace = ingest_module.os.replace
    interrupted = False

    def interrupt_commit(source: Path, destination: Path) -> None:
        nonlocal interrupted
        if (
            not interrupted
            and Path(destination) == tmp_corpus.settings.normalized_path.parent
        ):
            interrupted = True
            raise KeyboardInterrupt
        real_replace(source, destination)

    monkeypatch.setattr(ingest_module.os, "replace", interrupt_commit)

    with pytest.raises(KeyboardInterrupt):
        ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())

    assert {path: path.read_bytes() for path in prior} == prior


def test_interrupt_after_legacy_rename_restores_prior_artifacts(
    tmp_corpus: TmpCorpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    prior = {
        tmp_corpus.settings.normalized_path: b"prior records\n",
        tmp_corpus.settings.alignment_path: b"prior alignments\n",
        tmp_corpus.settings.report_path: b"prior report\n",
    }
    for path, payload in prior.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)

    real_replace = ingest_module.os.replace
    interrupted = False

    def interrupt_after_rename(source: Path, destination: Path) -> None:
        nonlocal interrupted
        real_replace(source, destination)
        if not interrupted and Path(source) == tmp_corpus.settings.normalized_path.parent:
            interrupted = True
            raise KeyboardInterrupt

    monkeypatch.setattr(ingest_module.os, "replace", interrupt_after_rename)

    with pytest.raises(KeyboardInterrupt):
        ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())

    assert {path: path.read_bytes() for path in prior} == prior


def test_pointer_swap_failure_keeps_previous_generation_active(
    tmp_corpus: TmpCorpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())
    previous_generation = tmp_corpus.settings.normalized_path.resolve().parent
    prior = {
        tmp_corpus.settings.normalized_path: (
            tmp_corpus.settings.normalized_path.read_bytes()
        ),
        tmp_corpus.settings.alignment_path: (
            tmp_corpus.settings.alignment_path.read_bytes()
        ),
        tmp_corpus.settings.report_path: tmp_corpus.settings.report_path.read_bytes(),
    }
    real_replace = ingest_module.os.replace
    failed = False

    def fail_pointer_swap(source: Path, destination: Path) -> None:
        nonlocal failed
        if not failed and Path(destination) == tmp_corpus.settings.normalized_path.parent:
            failed = True
            raise OSError("simulated pointer failure")
        real_replace(source, destination)

    monkeypatch.setattr(ingest_module.os, "replace", fail_pointer_swap)

    with pytest.raises(OSError, match="simulated pointer failure"):
        ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())

    assert tmp_corpus.settings.normalized_path.resolve().parent == previous_generation
    assert {path: path.read_bytes() for path in prior} == prior


def test_ingest_rejects_duplicate_chunk_ids(tmp_corpus: TmpCorpus) -> None:
    class DuplicateParser:
        def parse(self, path: Path, source: SourceVersion) -> list[ProvisionRecord]:
            record = ProvisionRecord.from_text(
                title=source.title,
                title_id=source.title_id,
                register_id=source.register_id,
                compilation_number=source.compilation_number,
                compilation_date=source.compilation_date,
                effective_from=source.effective_from,
                effective_to=source.effective_to,
                volume=source.volume,
                contents=source.contents,
                source_docx=source.source_docx,
                source_pdf=source.source_pdf,
                source_url=source.source_url,
                unincorporated_amendment_register_ids=(
                    source.unincorporated_amendment_register_ids
                ),
                instrument_kind=source.instrument_kind,
                amendment_status=source.amendment_status,
                provision="1",
                heading="Short title",
                source_text="This Act may be cited by its short title.",
            )
            return [record, record.model_copy()]

    with pytest.raises(IngestionError, match="duplicate chunk id"):
        ingest_manifest(tmp_corpus.settings, DuplicateParser(), PdfAligner())


def test_ingest_rejects_an_empty_source_volume(tmp_corpus: TmpCorpus) -> None:
    class EmptyParser:
        def parse(self, path: Path, source: SourceVersion) -> list[ProvisionRecord]:
            return []

    with pytest.raises(IngestionError, match="no records"):
        ingest_manifest(tmp_corpus.settings, EmptyParser(), PdfAligner())


def test_ingest_rejects_parser_metadata_drift(tmp_corpus: TmpCorpus) -> None:
    class WrongDateParser:
        def parse(self, path: Path, source: SourceVersion) -> list[ProvisionRecord]:
            return [
                ProvisionRecord.from_text(
                    title=source.title,
                    title_id=source.title_id,
                    register_id=source.register_id,
                    compilation_number=source.compilation_number,
                    compilation_date=source.compilation_date,
                    effective_from=date(1901, 1, 1),
                    effective_to=source.effective_to,
                    volume=source.volume,
                    contents=source.contents,
                    source_docx=source.source_docx,
                    source_pdf=source.source_pdf,
                    source_url=source.source_url,
                    unincorporated_amendment_register_ids=(
                        source.unincorporated_amendment_register_ids
                    ),
                    instrument_kind=source.instrument_kind,
                    amendment_status=source.amendment_status,
                    provision="1",
                    heading="Short title",
                    source_text="This Act may be cited by its short title.",
                )
            ]

    with pytest.raises(IngestionError, match="effective_from"):
        ingest_manifest(tmp_corpus.settings, WrongDateParser(), PdfAligner())


def test_manifest_rejects_duplicate_volume_numbers(tmp_corpus: TmpCorpus) -> None:
    volume = tmp_corpus.manifest["documents"][0]["volumes"][0]
    tmp_corpus.manifest["documents"][0]["volumes"].append(dict(volume))
    tmp_corpus.write_manifest()

    with pytest.raises(IngestionError, match="volume"):
        ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("docx", "raw/example/not-a-docx.pdf"),
        ("pdf", "raw\\example\\example.pdf"),
    ],
)
def test_manifest_rejects_wrong_suffix_and_windows_paths(
    tmp_corpus: TmpCorpus, field: str, value: str
) -> None:
    tmp_corpus.manifest["documents"][0]["volumes"][0][field] = value
    tmp_corpus.write_manifest()

    with pytest.raises(IngestionError, match=r"path|suffix"):
        ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())


def test_ingest_rejects_symlinked_generation_root(tmp_corpus: TmpCorpus) -> None:
    outside = tmp_corpus.settings.root / "outside-generations"
    outside.mkdir()
    generation_root = tmp_corpus.settings.manifest_path.parent / ".normalized-generations"
    generation_root.symlink_to(outside, target_is_directory=True)

    with pytest.raises(IngestionError, match="generation root"):
        ingest_manifest(tmp_corpus.settings, DocxParser(), PdfAligner())

    assert list(outside.iterdir()) == []


def test_as_made_source_mapping_uses_stable_register_source_id(
    tmp_corpus: TmpCorpus,
) -> None:
    document = tmp_corpus.manifest["documents"][0]
    document.update(
        {
            "title": "Treasury Laws Amendment Act 2026",
            "title_id": "C2026A00059",
            "register_id": "C2026A00059",
            "version": "as_made",
            "compilation_number": None,
            "compilation_date": None,
            "effective_from": None,
            "relevant_commencement_date": "2026-07-01",
        }
    )
    tmp_corpus.write_manifest()
    captured: list[SourceVersion] = []

    class CapturingParser:
        def parse(self, path: Path, source: SourceVersion) -> list[ProvisionRecord]:
            captured.append(source)
            return [
                ProvisionRecord.from_text(
                    title=source.title,
                    title_id=source.title_id,
                    register_id=source.register_id,
                    compilation_number=source.compilation_number,
                    compilation_date=source.compilation_date,
                    effective_from=source.effective_from,
                    effective_to=source.effective_to,
                    volume=source.volume,
                    contents=source.contents,
                    source_docx=source.source_docx,
                    source_pdf=source.source_pdf,
                    source_url=source.source_url,
                    unincorporated_amendment_register_ids=(
                        source.unincorporated_amendment_register_ids
                    ),
                    instrument_kind=source.instrument_kind,
                    amendment_status=source.amendment_status,
                    provision="1",
                    heading="Amendment",
                    source_text="The tariff legislation is amended.",
                )
            ]

    ingest_manifest(tmp_corpus.settings, CapturingParser(), PdfAligner())

    assert captured[0].source_id == "c2026a00059-v1"
    assert captured[0].instrument_kind == "amending_act"
    assert captured[0].amendment_status == "unincorporated"
    assert captured[0].compilation_date is None
