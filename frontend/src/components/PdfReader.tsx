import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { PDFDocumentProxy } from "pdfjs-dist";

import { motionSafeScrollBehavior } from "../motion";
import { matchPdfItemQuote } from "../pdfText";
import type {
  DocumentState,
  EnrichedCitation,
  PdfDocumentAdapter,
  PdfDocumentLoader,
  PdfRenderedPage,
  PdfTextItemBox,
  SourceVersion,
} from "../types";

export interface PdfReaderProps {
  citation: EnrichedCitation | null;
  sources: SourceVersion[];
  initialState?: DocumentState;
  loadDocument?: PdfDocumentLoader;
  onStateChange?(state: Pick<DocumentState, "source_id" | "page" | "zoom">): void;
}

interface LoadedDocument {
  source: SourceVersion;
  document: PdfDocumentAdapter;
}

export function PdfReader({
  citation,
  sources,
  initialState,
  loadDocument = loadPdfDocument,
  onStateChange,
}: PdfReaderProps) {
  const initialStateSourceId = initialState?.source_id;
  const initialStatePage = initialState?.page;
  const initialStateZoom = initialState?.zoom;
  const initialSource = citation?.source_id ?? initialStateSourceId ?? sources[0]?.source_id ?? null;
  const [sourceId, setSourceId] = useState<string | null>(initialSource);
  const [loaded, setLoaded] = useState<LoadedDocument | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [zoom, setZoom] = useState(initialStateZoom ?? 1);
  const [page, setPage] = useState(citation?.pdf_page_start ?? initialStatePage ?? 1);
  const [pageMemory, setPageMemory] = useState<Record<string, number>>({});
  const currentPosition = useRef({ sourceId, page });
  const documents = useRef(new Map<string, Promise<PdfDocumentAdapter>>());
  const pageElements = useRef(new Map<number, HTMLElement>());
  const documentScroller = useRef<HTMLDivElement>(null);
  const pageSyncFrame = useRef<number | null>(null);
  const pendingNavigationScroll = useRef(true);
  const source = sources.find((item) => item.source_id === sourceId) ?? null;
  const mappedPage = citation?.source_id === sourceId ? citation.pdf_page_start : null;
  const highlightQuote = citation?.source_id === sourceId ? citation.highlight_quote : null;
  const registerPage = useCallback((pageNumber: number, element: HTMLElement | null) => {
    if (element) pageElements.current.set(pageNumber, element);
    else pageElements.current.delete(pageNumber);
  }, []);

  useEffect(() => {
    if (!sourceId && sources[0]) setSourceId(sources[0].source_id);
  }, [sourceId, sources]);

  useEffect(() => {
    if (citation || initialStatePage === undefined || initialStateZoom === undefined) return;
    pendingNavigationScroll.current = true;
    setSourceId(initialStateSourceId ?? sources[0]?.source_id ?? null);
    setPage(initialStatePage);
    setZoom(initialStateZoom);
  }, [citation, initialStatePage, initialStateSourceId, initialStateZoom, sources]);

  useEffect(() => {
    currentPosition.current = { sourceId, page };
  }, [page, sourceId]);

  useEffect(() => {
    if (!citation) return;
    const previous = currentPosition.current;
    pendingNavigationScroll.current = true;
    setSourceId(citation.source_id);
    const target = citation.pdf_page_start ?? 1;
    setPage(target);
    setPageMemory((current) => ({
      ...current,
      ...(previous.sourceId && previous.sourceId !== citation.source_id
        ? { [previous.sourceId]: previous.page }
        : {}),
      [citation.source_id]: target,
    }));
  }, [citation]);

  useEffect(() => {
    if (!sourceId || !source) {
      setLoaded(null);
      return;
    }
    let current = true;
    setLoaded(null);
    setLoading(true);
    setError(null);
    let promise = documents.current.get(sourceId);
    if (!promise) {
      promise = loadDocument(sourceId, `/api/pdfs/${encodeURIComponent(sourceId)}`);
      documents.current.set(sourceId, promise);
    }
    void promise
      .then((document) => {
        if (!current) return;
        setLoaded({ source, document });
        setLoading(false);
        setPage((value) => clamp(value, 1, document.numPages));
      })
      .catch((reason: unknown) => {
        if (!current) return;
        documents.current.delete(sourceId);
        setError(reason instanceof Error ? reason.message : "The authorised PDF could not be opened");
        setLoading(false);
      });
    return () => { current = false; };
  }, [loadDocument, source, sourceId]);

  useEffect(() => {
    const cache = documents.current;
    return () => {
      if (pageSyncFrame.current !== null) {
        window.cancelAnimationFrame(pageSyncFrame.current);
        pageSyncFrame.current = null;
      }
      for (const promise of cache.values()) void promise.then((item) => item.destroy()).catch(() => undefined);
      cache.clear();
    };
  }, []);

  useEffect(() => {
    if (
      !loaded
      || loaded.source.source_id !== sourceId
      || !pendingNavigationScroll.current
    ) return;
    pendingNavigationScroll.current = false;
    const target = pageElements.current.get(page);
    target?.scrollIntoView({ block: "start", behavior: motionSafeScrollBehavior() });
  }, [loaded, page, sourceId, zoom]);

  useEffect(() => {
    onStateChange?.({ source_id: sourceId, page, zoom });
  }, [onStateChange, page, sourceId, zoom]);

  function chooseSource(nextSource: string) {
    if (sourceId) setPageMemory((current) => ({ ...current, [sourceId]: page }));
    const restored = pageMemory[nextSource] ?? 1;
    pendingNavigationScroll.current = true;
    setSourceId(nextSource);
    setPage(restored);
  }

  function choosePage(nextPage: number) {
    const pageCount = loaded?.document.numPages ?? 1;
    const normalized = clamp(nextPage, 1, pageCount);
    pendingNavigationScroll.current = true;
    setPage(normalized);
    if (sourceId) setPageMemory((current) => ({ ...current, [sourceId]: normalized }));
  }

  function syncPageFromScroll() {
    const scroller = documentScroller.current;
    if (!scroller) return;
    const viewport = scroller.getBoundingClientRect();
    const viewportCenter = (viewport.top + viewport.bottom) / 2;
    let nearestPage: number | null = null;
    let nearestDistance = Number.POSITIVE_INFINITY;
    for (const [pageNumber, element] of pageElements.current) {
      const bounds = element.getBoundingClientRect();
      if (bounds.bottom < viewport.top || bounds.top > viewport.bottom) continue;
      const distance = Math.abs((bounds.top + bounds.bottom) / 2 - viewportCenter);
      if (distance < nearestDistance) {
        nearestPage = pageNumber;
        nearestDistance = distance;
      }
    }
    if (nearestPage === null || nearestPage === page) return;
    pendingNavigationScroll.current = false;
    setPage(nearestPage);
    if (sourceId) setPageMemory((current) => ({ ...current, [sourceId]: nearestPage }));
  }

  function schedulePageSync() {
    if (pageSyncFrame.current !== null) return;
    pageSyncFrame.current = window.requestAnimationFrame(() => {
      pageSyncFrame.current = null;
      syncPageFromScroll();
    });
  }

  if (!sources.length) {
    return (
      <section className="pdf-reader pdf-empty" aria-label="Legislation reader">
        <span className="welcome-mark" aria-hidden="true">§</span>
        <h2>No legislation volumes are available</h2>
        <p>Build the corpus before opening the research workspace.</p>
      </section>
    );
  }

  return (
    <section
      className="pdf-reader"
      aria-label={source ? `${source.title} authorised PDF` : "Authorised legislation PDF"}
      data-source={sourceId ? `/api/pdfs/${sourceId}` : undefined}
    >
      <header className="reader-header">
        <div className="reader-title">
          <span className="eyebrow">Authorised source</span>
          <div>
            <h2>{source?.title ?? "Legislation"}</h2>
            {source ? <span className="volume-pill">Vol. {source.volume}</span> : null}
          </div>
        </div>
        <label className="source-select">
          <span>Legislation volume</span>
          <select value={sourceId ?? ""} onChange={(event) => chooseSource(event.target.value)}>
            {sources.map((item) => (
              <option value={item.source_id} key={item.source_id}>
                {item.title} · Vol. {item.volume}
              </option>
            ))}
          </select>
        </label>
      </header>

      <div className="reader-toolbar" role="toolbar" aria-label="PDF controls">
        <div className="toolbar-group">
          <button type="button" aria-label="Previous page" disabled={page <= 1} onClick={() => choosePage(page - 1)}>
            <svg viewBox="0 0 20 20" aria-hidden="true"><path d="m12.5 5-5 5 5 5" /></svg>
          </button>
          <span className="page-indicator">Page {page} of {loaded?.document.numPages ?? "…"}</span>
          <button type="button" aria-label="Next page" disabled={!loaded || page >= loaded.document.numPages} onClick={() => choosePage(page + 1)}>
            <svg viewBox="0 0 20 20" aria-hidden="true"><path d="m7.5 5 5 5-5 5" /></svg>
          </button>
        </div>
        <div className="toolbar-rule" />
        <div className="toolbar-group">
          <button type="button" aria-label="Zoom out" disabled={zoom <= 0.7} onClick={() => { pendingNavigationScroll.current = true; setZoom((value) => clamp(Number((value - 0.1).toFixed(1)), 0.7, 2)); }}>−</button>
          <span className="zoom-indicator">{Math.round(zoom * 100)}%</span>
          <button type="button" aria-label="Zoom in" disabled={zoom >= 2} onClick={() => { pendingNavigationScroll.current = true; setZoom((value) => clamp(Number((value + 0.1).toFixed(1)), 0.7, 2)); }}>+</button>
        </div>
        <div className="reader-toolbar__spacer" />
        {source ? (
          <a className="official-link" href={source.source_url} target="_blank" rel="noreferrer">
            Federal Register <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M5 3h8v8M13 3 4 12" /></svg>
          </a>
        ) : null}
      </div>

      {citation && citation.source_id === sourceId && citation.pdf_page_start === null ? (
        <div className="mapping-warning" role="alert">
          <span aria-hidden="true">!</span>
          <p><strong>No page mapping is available.</strong> The complete authorised PDF is open at page one.</p>
        </div>
      ) : null}
      {error ? <div className="reader-error" role="alert">{error}</div> : null}
      {loading ? <div className="reader-loading"><span className="spinner" /> Opening authorised PDF…</div> : null}

      <div
        ref={documentScroller}
        className="document-scroll"
        aria-label="Complete PDF document"
        onScroll={schedulePageSync}
      >
        {loaded ? Array.from({ length: loaded.document.numPages }, (_, index) => {
          const pageNumber = index + 1;
          return (
            <PdfPage
              key={`${loaded.document.sourceId}-${pageNumber}-${zoom}`}
              document={loaded.document}
              pageNumber={pageNumber}
              zoom={zoom}
              selected={pageNumber === page}
              quote={pageNumber === mappedPage ? highlightQuote : null}
              citationLabel={pageNumber === mappedPage ? citation?.label ?? null : null}
              register={registerPage}
              onFocus={() => {
                pendingNavigationScroll.current = false;
                setPage(pageNumber);
                if (sourceId) setPageMemory((current) => ({ ...current, [sourceId]: pageNumber }));
              }}
            />
          );
        }) : null}
      </div>

      {source ? (
        <footer className="reader-provenance">
          <div>
            <span className="provenance-label">Version</span>
            <strong>{source.compilation_number ?? source.register_id}</strong>
            <span>effective {formatDate(source.effective_from)}</span>
          </div>
          <div>
            <span className="provenance-label">Register ID</span>
            <strong>{source.register_id}</strong>
            <span>{source.contents ?? `Volume ${source.volume}`}</span>
          </div>
          {citation?.source_id === source.source_id ? (
            <div className="selected-provision">
              <span className="provenance-label">Selected citation</span>
              <strong>{citation.label}</strong>
              <span>{citation.note ?? citation.quote}</span>
            </div>
          ) : null}
        </footer>
      ) : null}
    </section>
  );
}

function PdfPage({
  document,
  pageNumber,
  zoom,
  selected,
  quote,
  citationLabel,
  register,
  onFocus,
}: {
  document: PdfDocumentAdapter;
  pageNumber: number;
  zoom: number;
  selected: boolean;
  quote: string | null;
  citationLabel: string | null;
  register(page: number, element: HTMLElement | null): void;
  onFocus(): void;
}) {
  const container = useRef<HTMLElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const textLayer = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(typeof IntersectionObserver === "undefined");
  const [rendered, setRendered] = useState<PdfRenderedPage | null>(null);
  const [pageSize, setPageSize] = useState<Pick<PdfRenderedPage, "width" | "height"> | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const element = container.current;
    register(pageNumber, element);
    if (!element || typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return () => register(pageNumber, null);
    }
    const observer = new IntersectionObserver(
      (entries) => {
        const entry = entries.find((candidate) => candidate.target === element);
        if (entry) setVisible(entry.isIntersecting);
      },
      { rootMargin: "900px 0px" },
    );
    observer.observe(element);
    return () => { observer.disconnect(); register(pageNumber, null); };
  }, [pageNumber, register]);

  useEffect(() => {
    if (!canvas.current || !textLayer.current) return;
    if (!visible) {
      canvas.current.width = 1;
      canvas.current.height = 1;
      textLayer.current.replaceChildren();
      setRendered(null);
      return;
    }
    let current = true;
    const controller = new AbortController();
    void document
      .renderPage(pageNumber, canvas.current, textLayer.current, zoom, controller.signal)
      .then((renderedPage) => {
        if (current) {
          setRendered(renderedPage);
          setPageSize({ width: renderedPage.width, height: renderedPage.height });
          setFailed(false);
        }
      })
      .catch(() => { if (current && !controller.signal.aborted) setFailed(true); });
    return () => { current = false; controller.abort(); };
  }, [document, pageNumber, visible, zoom]);

  const ranges = useMemo(
    () => (rendered && quote ? matchPdfItemQuote(rendered.items, quote) : []),
    [quote, rendered],
  );

  return (
    <article
      ref={container}
      className={`pdf-page${selected ? " pdf-page-selected" : ""}`}
      data-page={pageNumber}
      aria-label={`PDF page ${pageNumber}`}
      tabIndex={selected ? 0 : -1}
      onFocus={onFocus}
    >
      <span className="pdf-page-number" aria-hidden="true">{pageNumber}</span>
      <div className="pdf-page-surface" style={rendered ?? pageSize ?? undefined}>
        <canvas ref={canvas} />
        <div ref={textLayer} className="pdf-text-layer" />
        <div className="pdf-highlight-layer" aria-hidden="true">
          {rendered ? ranges.map((range) => {
            const item = rendered.items[range.itemIndex];
            const characterWidth = item.width / Math.max(1, item.text.length);
            return (
              <span
                key={`${range.itemIndex}-${range.start}`}
                data-testid="quote-highlight"
                className="quote-highlight"
                style={{
                  left: item.left + characterWidth * range.start,
                  top: item.top,
                  width: characterWidth * (range.end - range.start),
                  height: item.height,
                }}
              />
            );
          }) : null}
        </div>
        {rendered && citationLabel && (!quote || ranges.length === 0) ? (
          <div className="page-fallback-marker" role="status" aria-label="Citation location fallback">
            <span />
            <p><strong>{citationLabel}</strong>The cited page is open, but the passage could not be matched exactly.</p>
          </div>
        ) : null}
        {failed ? <div className="page-render-error">Page {pageNumber} could not be rendered.</div> : null}
      </div>
    </article>
  );
}

async function loadPdfDocument(sourceId: string, url: string): Promise<PdfDocumentAdapter> {
  const [{ GlobalWorkerOptions, getDocument }, { default: workerUrl }] = await Promise.all([
    import("pdfjs-dist"),
    import("pdfjs-dist/build/pdf.worker.min.mjs?url"),
  ]);
  GlobalWorkerOptions.workerSrc = workerUrl;
  const loadingTask = getDocument({ url, withCredentials: false });
  const proxy = await loadingTask.promise;
  return new PdfJsAdapter(sourceId, proxy, () => loadingTask.destroy());
}

class PdfJsAdapter implements PdfDocumentAdapter {
  readonly numPages: number;

  constructor(
    readonly sourceId: string,
    private readonly proxy: PDFDocumentProxy,
    private readonly dispose: () => Promise<void>,
  ) {
    this.numPages = proxy.numPages;
  }

  async renderPage(
    pageNumber: number,
    canvas: HTMLCanvasElement,
    textLayer: HTMLElement,
    scale: number,
    signal?: AbortSignal,
  ) {
    const page = await this.proxy.getPage(pageNumber);
    throwIfAborted(signal);
    const viewport = page.getViewport({ scale });
    const outputScale = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.floor(viewport.width * outputScale);
    canvas.height = Math.floor(viewport.height * outputScale);
    canvas.style.width = `${viewport.width}px`;
    canvas.style.height = `${viewport.height}px`;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("Canvas rendering is unavailable in this browser");
    const renderTask = page.render({
      canvas,
      canvasContext: context,
      viewport,
      transform: outputScale === 1 ? undefined : [outputScale, 0, 0, outputScale, 0, 0],
    });
    const cancel = () => renderTask.cancel();
    signal?.addEventListener("abort", cancel, { once: true });
    try {
      await renderTask.promise;
    } finally {
      signal?.removeEventListener("abort", cancel);
    }
    throwIfAborted(signal);

    const text = await page.getTextContent();
    throwIfAborted(signal);
    const items: PdfTextItemBox[] = [];
    textLayer.replaceChildren();
    for (const raw of text.items) {
      if (!("str" in raw)) continue;
      const transform = multiplyTransforms(viewport.transform, raw.transform);
      const height = Math.max(1, Math.hypot(transform[2], transform[3]));
      const box: PdfTextItemBox = {
        text: raw.str,
        breakAfter: raw.hasEOL,
        left: transform[4],
        top: transform[5] - height,
        width: Math.max(1, raw.width * scale),
        height,
      };
      items.push(box);
      const span = document.createElement("span");
      span.textContent = raw.str;
      Object.assign(span.style, {
        left: `${box.left}px`,
        top: `${box.top}px`,
        width: `${box.width}px`,
        height: `${box.height}px`,
        fontSize: `${box.height}px`,
      });
      textLayer.append(span);
    }
    return { width: viewport.width, height: viewport.height, items };
  }

  async destroy() {
    await this.dispose();
  }
}

function clamp(value: number, minimum: number, maximum: number) {
  return Math.min(maximum, Math.max(minimum, value));
}

function multiplyTransforms(left: number[], right: number[]) {
  return [
    left[0] * right[0] + left[2] * right[1],
    left[1] * right[0] + left[3] * right[1],
    left[0] * right[2] + left[2] * right[3],
    left[1] * right[2] + left[3] * right[3],
    left[0] * right[4] + left[2] * right[5] + left[4],
    left[1] * right[4] + left[3] * right[5] + left[5],
  ];
}

function formatDate(value: string) {
  const parsed = new Date(`${value}T00:00:00Z`);
  return Number.isNaN(parsed.getTime())
    ? value
    : new Intl.DateTimeFormat("en-AU", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }).format(parsed);
}

function throwIfAborted(signal?: AbortSignal) {
  if (signal?.aborted) throw new DOMException("PDF page render aborted", "AbortError");
}
