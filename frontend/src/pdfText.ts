export interface PdfQuoteRange {
  itemIndex: number;
  start: number;
  end: number;
}

export interface PdfQuoteItem {
  text: string;
  breakAfter?: boolean;
}

interface SourceOffset {
  itemIndex: number;
  offset: number;
}

interface NormalizedWithOffsets {
  text: string;
  offsets: Array<SourceOffset | null>;
}

const CHARACTER_EQUIVALENTS: Record<string, string> = {
  "\u2018": "'",
  "\u2019": "'",
  "\u201a": "'",
  "\u201c": '"',
  "\u201d": '"',
  "\u201e": '"',
  "\u2010": "-",
  "\u2011": "-",
  "\u2012": "-",
  "\u2013": "-",
  "\u2014": "-",
  "\u2212": "-",
};

export function normalizePdfText(value: string): string {
  return normalizeItems([{ text: value }]).text;
}

export function matchPdfQuote(items: string[], quote: string): PdfQuoteRange[] {
  return matchPdfItemQuote(items.map((text) => ({ text })), quote);
}

export function matchPdfItemQuote(items: PdfQuoteItem[], quote: string): PdfQuoteRange[] {
  const haystack = normalizeItems(items);
  const needle = normalizePdfText(quote).toLocaleLowerCase("en-AU").trim();
  if (!needle) return [];
  const start = haystack.text.toLocaleLowerCase("en-AU").indexOf(needle);
  if (start < 0) return [];
  const selected = haystack.offsets.slice(start, start + needle.length);
  const ranges = new Map<number, { start: number; end: number }>();
  for (const position of selected) {
    if (!position) continue;
    const range = ranges.get(position.itemIndex);
    if (range) {
      range.start = Math.min(range.start, position.offset);
      range.end = Math.max(range.end, position.offset + 1);
    } else {
      ranges.set(position.itemIndex, { start: position.offset, end: position.offset + 1 });
    }
  }
  return [...ranges.entries()]
    .sort(([left], [right]) => left - right)
    .map(([itemIndex, range]) => ({ itemIndex, ...range }));
}

function normalizeItems(items: PdfQuoteItem[]): NormalizedWithOffsets {
  const characters: string[] = [];
  const offsets: Array<SourceOffset | null> = [];
  let precedingWhitespace = false;

  items.forEach((item, itemIndex) => {
    for (let offset = 0; offset < item.text.length; offset += 1) {
      const raw = item.text[offset];
      if (raw === "\u00ad" || raw === "\u200b") continue;
      const normalized = (CHARACTER_EQUIVALENTS[raw] ?? raw).normalize("NFKC");
      for (const character of normalized) {
        if (/\s/u.test(character)) {
          if (precedingWhitespace || characters.length === 0) continue;
          characters.push(" ");
          offsets.push({ itemIndex, offset });
          precedingWhitespace = true;
        } else {
          characters.push(character);
          offsets.push({ itemIndex, offset });
          precedingWhitespace = false;
        }
      }
    }
    if (item.breakAfter && !precedingWhitespace && characters.length) {
      characters.push(" ");
      offsets.push(null);
      precedingWhitespace = true;
    }
  });

  while (characters.at(-1) === " ") {
    characters.pop();
    offsets.pop();
  }
  return { text: characters.join(""), offsets };
}
