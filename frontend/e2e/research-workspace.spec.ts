import { expect, test, type Route } from "@playwright/test";

const conversation = {
  id: "conversation-1",
  title: "Authorities to deal",
  codex_session_id: null,
  status: "idle",
  created_at: "2026-07-17T00:00:00Z",
  updated_at: "2026-07-17T00:00:00Z",
  last_turn_id: null,
  last_as_of: "2026-06-30",
};

const source = {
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
  source_docx: "corpus/raw/customs-act-volume-1.docx",
  source_pdf: "corpus/raw/customs-act-volume-1.pdf",
  source_url: "https://www.legislation.gov.au/C1901A00006",
  docx_url: null,
  pdf_url: null,
  unincorporated_amendment_register_ids: [],
  instrument_kind: "act",
  amendment_status: "not_applicable",
};

const citation = {
  chunk_id: "C1901A00006:71aaai:v1:c1",
  label: "Customs Act 1901 s 71AAAI",
  quote: "The Collector may grant an authority to deal",
  note: "The provision permits the Collector to grant an authority.",
  title: source.title,
  title_id: source.title_id,
  register_id: source.register_id,
  compilation_number: source.compilation_number,
  effective_from: source.effective_from,
  effective_to: null,
  source_id: source.source_id,
  source_pdf: source.source_pdf,
  pdf_page_start: 1,
  pdf_page_end: 1,
  highlight_quote: "Collector may grant an authority to deal",
};

test("asks a question, streams an answer, and highlights the cited PDF passage", async ({ page }, testInfo) => {
  let completed = false;
  let postedTurn: Record<string, unknown> | null = null;

  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;

    if (path === "/api/conversations" && request.method() === "GET") {
      return json(route, [conversation]);
    }
    if (path === "/api/sources") return json(route, [source]);
    if (path === "/api/conversations/conversation-1/messages") {
      return json(route, completed ? completedMessages : []);
    }
    if (path === "/api/conversations/conversation-1/document-state" && request.method() === "GET") {
      return json(route, { title: "Not Found", status: 404 }, 404);
    }
    if (path === "/api/conversations/conversation-1/document-state" && request.method() === "PUT") {
      return json(route, JSON.parse(request.postData() ?? "{}"));
    }
    if (path === "/api/conversations/conversation-1/turns" && request.method() === "POST") {
      postedTurn = JSON.parse(request.postData() ?? "{}") as Record<string, unknown>;
      return json(route, {
        id: "turn-1",
        conversation_id: conversation.id,
        state: "running",
        child_pid: null,
        error: null,
        as_of: "2026-07-01",
        created_at: "2026-07-17T00:00:01Z",
        updated_at: "2026-07-17T00:00:01Z",
      });
    }
    if (path === "/api/turns/turn-1/events") {
      completed = true;
      return route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        headers: { "Cache-Control": "no-cache" },
        body: sse([
          ["1", "retrieval", { query: "authority to deal", as_of: "2026-07-01", hits: [{ chunk_id: citation.chunk_id }] }],
          ["2", "status", { event: "turn.started" }],
          ["3", "delta", { text: "The Collector may grant an **authority to deal**." }],
          ["4", "citation", citation],
          ["5", "complete", { message_id: "answer-1", citation_count: 1 }],
        ]),
      });
    }
    if (path === `/api/pdfs/${source.source_id}`) {
      return route.fulfill({
        status: 200,
        contentType: "application/pdf",
        headers: { "Accept-Ranges": "bytes" },
        body: minimalPdf("The Collector may grant an authority to deal"),
      });
    }

    return json(route, { title: "Unexpected test request", detail: `${request.method()} ${path}` }, 500);
  });

  await page.goto("/research/conversation-1");
  await expect(page.getByRole("heading", { name: "Authorities to deal" })).toBeVisible();

  await page.getByLabel("Research date").fill("2026-07-01");
  await page.getByLabel("Ask about customs law").fill("What is an authority to deal?");
  await page.getByRole("button", { name: "Send" }).click();
  await expect.poll(() => postedTurn).toEqual({
    question: "What is an authority to deal?",
    as_of: "2026-07-01",
  });

  await expect(page.getByText("The Collector may grant an authority to deal.")).toBeVisible();
  await expect(page.getByText("As at 1 July 2026")).toBeVisible();
  const citationChip = page.getByRole("button", { name: /Customs Act 1901 s 71AAAI/ });
  await expect(citationChip).toBeVisible();
  await citationChip.click();

  await expect(page.getByText("Page 1 of 1")).toBeVisible();
  await expect(page.getByTestId("quote-highlight")).toHaveCount(1);
  await expect(page.getByText("C2026C00161", { exact: true })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("research-workspace.png"), fullPage: true });
});

const completedMessages = [
  {
    id: "question-1",
    conversation_id: conversation.id,
    turn_id: "turn-1",
    role: "user",
    content: "What is an authority to deal?",
    structured_payload: null,
    failed: false,
    created_at: "2026-07-17T00:00:01Z",
    citations: [],
  },
  {
    id: "answer-1",
    conversation_id: conversation.id,
    turn_id: "turn-1",
    role: "assistant",
    content: "The Collector may grant an **authority to deal**.",
    structured_payload: {
      answer_markdown: "The Collector may grant an **authority to deal**.",
      research_date: "2026-07-01",
    },
    failed: false,
    created_at: "2026-07-17T00:00:02Z",
    citations: [citation],
  },
];

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

function sse(events: Array<[string, string, object]>) {
  return events
    .map(([id, event, data]) => `id: ${id}\nevent: ${event}\ndata: ${JSON.stringify(data)}\n\n`)
    .join("");
}

function minimalPdf(text: string) {
  const escaped = text.replaceAll("\\", "\\\\").replaceAll("(", "\\(").replaceAll(")", "\\)");
  const stream = `BT\n/F1 16 Tf\n72 720 Td\n(${escaped}) Tj\nET\n`;
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    `<< /Length ${Buffer.byteLength(stream)} >>\nstream\n${stream}endstream`,
  ];
  let pdf = "%PDF-1.4\n";
  const offsets = [0];
  objects.forEach((object, index) => {
    offsets.push(Buffer.byteLength(pdf));
    pdf += `${index + 1} 0 obj\n${object}\nendobj\n`;
  });
  const xref = Buffer.byteLength(pdf);
  pdf += `xref\n0 ${objects.length + 1}\n`;
  pdf += "0000000000 65535 f \n";
  pdf += offsets.slice(1).map((offset) => `${offset.toString().padStart(10, "0")} 00000 n \n`).join("");
  pdf += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(pdf, "ascii");
}
