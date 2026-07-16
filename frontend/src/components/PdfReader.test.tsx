import { StrictMode } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { matchPdfItemQuote, matchPdfQuote, normalizePdfText } from "../pdfText";
import type { EnrichedCitation, PdfDocumentAdapter, SourceVersion } from "../types";
import { PdfReader } from "./PdfReader";

const source: SourceVersion = {
  source_id: "c2026c00161-v1",
  title: "Customs Act 1901",
  title_id: "C1901A00006",
  register_id: "C2026C00161",
  compilation_number: "C61",
  compilation_date: "2026-03-28",
  effective_from: "2026-03-28",
  effective_to: null,
  volume: 1,
  contents: "Sections 1–183UC",
  source_docx: "act.docx",
  source_pdf: "act.pdf",
  source_url: "https://www.legislation.gov.au/C1901A00006",
  docx_url: null,
  pdf_url: null,
  unincorporated_amendment_register_ids: [],
  instrument_kind: "act",
  amendment_status: "not_applicable",
};

function citation(overrides: Partial<EnrichedCitation> = {}): EnrichedCitation {
  return {
    chunk_id: "C1901A00006:71aaai:v1:c1",
    label: "Customs Act 1901 s 71AAAI",
    quote: "The Collector may grant an authority to deal",
    note: null,
    title: source.title,
    title_id: source.title_id,
    register_id: source.register_id,
    compilation_number: source.compilation_number,
    effective_from: source.effective_from,
    effective_to: null,
    source_id: source.source_id,
    source_pdf: source.source_pdf,
    pdf_page_start: 2,
    pdf_page_end: 2,
    highlight_quote: "Collector may grant an authority to deal",
    ...overrides,
  };
}

function adapter(items = ["The Collector may grant", " an authority\u00a0to deal", " with the goods."]): PdfDocumentAdapter {
  return {
    sourceId: source.source_id,
    numPages: 3,
    async renderPage(page, canvas, textLayer) {
      canvas.width = 600;
      canvas.height = 800;
      textLayer.replaceChildren();
      return {
        width: 600,
        height: 800,
        items: items.map((text, index) => ({
          text,
          left: 40 + index * 120,
          top: 120,
          width: 118,
          height: 18,
        })),
      };
    },
    destroy: vi.fn(async () => undefined),
  };
}

describe("PDF quote matching", () => {
  it("normalizes Unicode spaces, smart punctuation, and soft hyphens", () => {
    expect(normalizePdfText("authority\u00a0to soft\u00adhyphen – ‘goods’")).toBe("authority to softhyphen - 'goods'");
  });

  it("matches the register record-separator artifact as a dash", () => {
    expect(normalizePdfText("authority\u001edeal")).toBe(normalizePdfText("authority-deal"));
  });

  it("returns ranges spanning PDF text items", () => {
    const items = ["The Collector may grant", " an authority\u00a0to deal", " with the goods."];
    expect(matchPdfQuote(items, "Collector may grant an authority to deal")).toEqual([
      { itemIndex: 0, start: 4, end: 23 },
      { itemIndex: 1, start: 0, end: 21 },
    ]);
  });

  it("preserves a word boundary when PDF.js reports an end-of-line item", () => {
    expect(matchPdfItemQuote(
      [
        { text: "Collector may", breakAfter: true },
        { text: "grant an authority" },
      ],
      "may grant",
    )).toEqual([
      { itemIndex: 0, start: 10, end: 13 },
      { itemIndex: 1, start: 0, end: 5 },
    ]);
  });

  it("matches ordinary hyphenation when PDF text wraps after the hyphen", () => {
    const ranges = matchPdfItemQuote(
      [
        { text: "self-", breakAfter: true },
        { text: "assessed clearance declaration" },
      ],
      "self-assessed clearance declaration",
    );

    expect(ranges.map((range) => range.itemIndex)).toEqual([0, 1]);
  });

  it("treats generated table pipes as spacing", () => {
    expect(matchPdfQuote(
      ["0101.21.00 --Pure-bred breeding animals Free"],
      "0101.21.00 | --Pure-bred breeding animals | Free",
    )).not.toEqual([]);
  });
});

describe("complete authorised PDF reader", () => {
  it("creates a fresh PDF adapter after the StrictMode effect cleanup", async () => {
    const adapters: PdfDocumentAdapter[] = [];
    const loadDocument = vi.fn(async () => {
      const document = adapter();
      adapters.push(document);
      return document;
    });
    render(
      <StrictMode>
        <PdfReader citation={citation()} sources={[source]} loadDocument={loadDocument} />
      </StrictMode>,
    );

    expect(await screen.findByText("Page 2 of 3")).toBeVisible();
    expect(loadDocument).toHaveBeenCalledTimes(2);
    expect(adapters[0].destroy).toHaveBeenCalledTimes(1);
  });

  it("opens the cited volume at its mapped page and draws exact highlight rectangles", async () => {
    render(<PdfReader citation={citation()} sources={[source]} loadDocument={async () => adapter()} />);
    const document = await screen.findByLabelText("Customs Act 1901 authorised PDF");
    expect(document).toHaveAttribute("data-source", "/api/pdfs/c2026c00161-v1");
    expect(await screen.findByText("Page 2 of 3")).toBeVisible();
    expect(await screen.findAllByTestId("quote-highlight")).toHaveLength(2);
    expect(screen.getByText(/C61/)).toBeVisible();
  });

  it("shows an amber page marker when the quote cannot be matched", async () => {
    render(<PdfReader citation={citation({ highlight_quote: "not present" })} sources={[source]} loadDocument={async () => adapter()} />);
    expect(await screen.findByRole("status", { name: "Citation location fallback" })).toHaveTextContent("passage could not be matched");
  });

  it("shows the labelled page marker when the citation has no highlight quote", async () => {
    render(<PdfReader citation={citation({ highlight_quote: null })} sources={[source]} loadDocument={async () => adapter()} />);
    expect(await screen.findByRole("status", { name: "Citation location fallback" })).toHaveTextContent("Customs Act 1901 s 71AAAI");
  });

  it("opens page one with a mapping warning when no mapped page exists", async () => {
    render(<PdfReader citation={citation({ pdf_page_start: null, pdf_page_end: null })} sources={[source]} loadDocument={async () => adapter()} />);
    expect(await screen.findByText("Page 1 of 3")).toBeVisible();
    expect(screen.getByRole("alert")).toHaveTextContent("No page mapping is available");
  });

  it("supports page, zoom, source controls, and source metadata", async () => {
    const user = userEvent.setup();
    const second = { ...source, source_id: "c2015c00189-v1", title: "Customs Regulation 2015", register_id: "C2015C00189" };
    const loads: string[] = [];
    render(
      <PdfReader
        citation={citation()}
        sources={[source, second]}
        loadDocument={async (sourceId) => {
          loads.push(sourceId);
          return { ...adapter(), sourceId };
        }}
      />,
    );
    await screen.findByText("Page 2 of 3");
    await user.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.getByText("Page 3 of 3")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(screen.getByText("110%")) .toBeVisible();
    await user.selectOptions(screen.getByLabelText("Legislation volume"), second.source_id);
    await waitFor(() => expect(loads).toContain(second.source_id));
    expect(screen.getByText("Customs Regulation 2015")).toBeVisible();
  });

  it("retains the last page for a visited volume when switching sources", async () => {
    const user = userEvent.setup();
    const second = { ...source, source_id: "c2015c00189-v1", title: "Customs Regulation 2015", register_id: "C2015C00189" };
    render(<PdfReader citation={citation()} sources={[source, second]} loadDocument={async (id) => ({ ...adapter(), sourceId: id })} />);
    await screen.findByText("Page 2 of 3");
    await user.click(screen.getByRole("button", { name: "Next page" }));
    await user.selectOptions(screen.getByLabelText("Legislation volume"), second.source_id);
    await screen.findByText("Customs Regulation 2015");
    await user.selectOptions(screen.getByLabelText("Legislation volume"), source.source_id);
    expect(await screen.findByText("Page 3 of 3")).toBeVisible();
  });

  it("waits for the selected source document before consuming its navigation request", async () => {
    const user = userEvent.setup();
    const second = { ...source, source_id: "c2015c00189-v1", title: "Customs Regulation 2015", register_id: "C2015C00189" };
    const secondDocument = deferred<PdfDocumentAdapter>();
    render(
      <PdfReader
        citation={citation()}
        sources={[source, second]}
        loadDocument={async (id) => id === second.source_id
          ? secondDocument.promise
          : adapter()}
      />,
    );
    await screen.findByText("Page 2 of 3");
    const scrollIntoView = vi.mocked(HTMLElement.prototype.scrollIntoView);
    scrollIntoView.mockClear();

    await user.selectOptions(screen.getByLabelText("Legislation volume"), second.source_id);
    await screen.findByText("Customs Regulation 2015");
    expect(scrollIntoView).not.toHaveBeenCalled();
    expect(screen.queryByLabelText("PDF page 1")).not.toBeInTheDocument();

    act(() => secondDocument.resolve({ ...adapter(), sourceId: second.source_id }));
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(1));
  });

  it("remembers a saved source page before a citation switches volumes", async () => {
    const user = userEvent.setup();
    const second = { ...source, source_id: "c2015c00189-v1", title: "Customs Regulation 2015", register_id: "C2015C00189" };
    const loadDocument = async (id: string) => ({ ...adapter(), sourceId: id });
    const { rerender } = render(
      <PdfReader
        citation={null}
        sources={[source, second]}
        initialState={{ source_id: source.source_id, page: 3, zoom: 1, split_ratio: 0.43 }}
        loadDocument={loadDocument}
      />,
    );
    await screen.findByText("Page 3 of 3");

    rerender(
      <PdfReader
        citation={citation({ source_id: second.source_id, title: second.title, register_id: second.register_id, pdf_page_start: 2, pdf_page_end: 2 })}
        sources={[source, second]}
        initialState={{ source_id: source.source_id, page: 3, zoom: 1, split_ratio: 0.43 }}
        loadDocument={loadDocument}
      />,
    );
    await screen.findByText("Customs Regulation 2015");
    await screen.findByText("Page 2 of 3");
    await user.selectOptions(screen.getByLabelText("Legislation volume"), source.source_id);

    expect(await screen.findByText("Page 3 of 3")).toBeVisible();
  });

  it("tracks and persists the page reached by continuous manual scrolling", async () => {
    const states: Array<{ source_id: string | null; page: number; zoom: number }> = [];
    render(
      <PdfReader
        citation={null}
        sources={[source]}
        initialState={{ source_id: source.source_id, page: 1, zoom: 1, split_ratio: 0.43 }}
        loadDocument={async () => adapter()}
        onStateChange={(state) => states.push(state)}
      />,
    );
    await screen.findByText("Page 1 of 3");
    const scroller = screen.getByLabelText("Complete PDF document");
    vi.spyOn(scroller, "getBoundingClientRect").mockReturnValue(rect(0, 800));
    vi.spyOn(screen.getByLabelText("PDF page 1"), "getBoundingClientRect").mockReturnValue(rect(-1600, -800));
    vi.spyOn(screen.getByLabelText("PDF page 2"), "getBoundingClientRect").mockReturnValue(rect(-790, -10));
    vi.spyOn(screen.getByLabelText("PDF page 3"), "getBoundingClientRect").mockReturnValue(rect(10, 810));
    const scrollIntoView = vi.mocked(HTMLElement.prototype.scrollIntoView);
    scrollIntoView.mockClear();

    fireEvent.scroll(scroller);

    expect(await screen.findByText("Page 3 of 3")).toBeVisible();
    await waitFor(() => expect(states.at(-1)?.page).toBe(3));
    expect(scrollIntoView).not.toHaveBeenCalled();
  });

  it("jumps directly to cited pages instead of animating through the complete PDF", async () => {
    const scrollIntoView = vi.mocked(HTMLElement.prototype.scrollIntoView);
    scrollIntoView.mockClear();

    render(<PdfReader citation={citation()} sources={[source]} loadDocument={async () => adapter()} />);
    await screen.findByText("Page 2 of 3");

    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledWith({
      block: "start",
      behavior: "auto",
    }));
  });

  it("does not animate PDF navigation when reduced motion is requested", async () => {
    const originalMatchMedia = window.matchMedia;
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: query === "(prefers-reduced-motion: reduce)",
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));
    const scrollIntoView = vi.mocked(HTMLElement.prototype.scrollIntoView);
    scrollIntoView.mockClear();
    try {
      render(<PdfReader citation={citation()} sources={[source]} loadDocument={async () => adapter()} />);
      await screen.findByText("Page 2 of 3");

      await waitFor(() => expect(scrollIntoView).toHaveBeenCalledWith({ block: "start", behavior: "auto" }));
    } finally {
      window.matchMedia = originalMatchMedia;
    }
  });

  it("keeps only the selected PDF page in the keyboard tab order", async () => {
    render(<PdfReader citation={citation()} sources={[source]} loadDocument={async () => adapter()} />);
    expect(await screen.findByText("Page 2 of 3")).toBeVisible();
    expect(screen.getByLabelText("PDF page 1")).toHaveAttribute("tabindex", "-1");
    expect(screen.getByLabelText("PDF page 2")).toHaveAttribute("tabindex", "0");
    expect(screen.getByLabelText("PDF page 3")).toHaveAttribute("tabindex", "-1");
  });

  it("aborts obsolete page renders when zoom remounts the page window", async () => {
    const signals: Array<AbortSignal | undefined> = [];
    const document: PdfDocumentAdapter = {
      ...adapter(),
      renderPage(_page, _canvas, _textLayer, _scale, signal) {
        signals.push(signal);
        return new Promise(() => undefined);
      },
    };
    const user = userEvent.setup();
    render(<PdfReader citation={citation()} sources={[source]} loadDocument={async () => document} />);
    await screen.findByText("Page 2 of 3");
    await waitFor(() => expect(signals).toHaveLength(3));

    await user.click(screen.getByRole("button", { name: "Zoom in" }));

    await waitFor(() => expect(signals.slice(0, 3).every((signal) => signal?.aborted)).toBe(true));
  });
});

function rect(top: number, bottom: number): DOMRect {
  return {
    x: 0,
    y: top,
    top,
    bottom,
    left: 0,
    right: 600,
    width: 600,
    height: bottom - top,
    toJSON: () => ({}),
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((promiseResolve) => { resolve = promiseResolve; });
  return { promise, resolve };
}
