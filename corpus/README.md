# Australian customs legislation corpus

Downloaded from the Australian Government's Federal Register of Legislation on
2026-07-16 (Australia/Melbourne).

## Corpus contents

| Title | Register version | Compilation date / effect | Files |
| --- | --- | --- | --- |
| Customs Act 1901 | C2026C00161, compilation 191 | 2026-03-28 | 5 Word volumes and 5 authorised PDF volumes |
| Customs Tariff Act 1995 | C2026C00158, compilation 98, rectified version | 2026-04-01 to 2026-06-30 | 7 Word volumes and 7 authorised PDF volumes |
| Customs Regulation 2015 | F2026C00589, compilation 38 | 2026-07-01 | Word and authorised PDF |
| Treasury Laws Amendment (Fuel Excise Relief No. 2) Act 2026 | C2026A00059, as made | Schedule 1 commenced 2026-07-01 | Word and authorised PDF |

The official title corresponding to the requested "Customs Duty Act" is the
**Customs Tariff Act 1995**, which imposes customs duties and contains the tariff
schedules.

## Important currency note

At download time, the Register marked the Customs Tariff Act 1995 as having a
commenced unincorporated amendment. Its latest compilation (C98) ceased to be
current at the end of 2026-06-30. Schedule 1 items 1-4 of the Treasury Laws
Amendment (Fuel Excise Relief No. 2) Act 2026 commenced on 2026-07-01 and are
included in `raw/unincorporated-amendments/`.

For questions about the tariff on or after 2026-07-01, retrieve from both the
C98 compilation and that amending Act. Do not present C98 by itself as the fully
current tariff law. The Register reported no commenced unincorporated amendments
for the Customs Act 1901 or Customs Regulation 2015 at download time.

## RAG ingestion guidance

- Use the `.docx` files for text extraction and the corresponding authorised
  PDFs as the citation/source-of-truth copies. Do not index both formats as
  separate content, or retrieval results will be duplicated.
- Chunk on legislative structure: Part, Division, section/regulation, Schedule,
  tariff heading and item. Keep subsections with their parent provision where
  practical.
- Store at least: `title`, `title_id`, `register_id`, `compilation_number`,
  `compilation_date`, `effective_from`, `effective_to`, `volume`, `provision`,
  `source_url`, and `downloaded_at`.
- Preserve endnotes separately from operative provisions. They are useful for
  amendment history but can pollute answers if retrieved as substantive law.
- Recheck each title's `/latest` page before production use. Legislation changes,
  and a later compilation may supersede these files.

See `manifest.json` for exact source URLs and volume boundaries. `SHA256SUMS`
contains integrity hashes for every downloaded file.

This corpus is not legal advice. The Federal Register should be checked for the
law applying at the relevant date.
