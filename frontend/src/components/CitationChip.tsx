import type { EnrichedCitation } from "../types";

interface CitationChipProps {
  citation: EnrichedCitation;
  selected: boolean;
  onSelect(citation: EnrichedCitation): void;
  ordinal?: number;
}

export function CitationChip({ citation, selected, onSelect, ordinal }: CitationChipProps) {
  const page = citation.pdf_page_start ? `, page ${citation.pdf_page_start}` : ", page mapping unavailable";
  return (
    <button
      type="button"
      className="citation-chip"
      aria-pressed={selected}
      aria-label={`${citation.label}${page}`}
      onClick={() => onSelect(citation)}
    >
      {ordinal ? <span className="citation-chip__number">{ordinal}</span> : null}
      <span>{citation.label}</span>
      <svg viewBox="0 0 16 16" aria-hidden="true">
        <path d="M5 3.5h7.5V11M12 4 4 12" />
      </svg>
    </button>
  );
}
