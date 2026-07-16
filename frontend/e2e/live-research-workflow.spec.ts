import { expect, test } from "@playwright/test";

const liveUrl = process.env.CUSTOMS_RAG_LIVE_URL;

test.skip(!liveUrl, "set CUSTOMS_RAG_LIVE_URL to run against a real service");

test("completes a real dated research turn and opens the highlighted official PDF", async ({ page, request }) => {
  test.setTimeout(360_000);
  const title = `Live acceptance ${Date.now()}`;
  let conversationId: string | null = null;
  const postedTurns: Record<string, unknown>[] = [];

  page.on("request", (request) => {
    if (request.method() !== "POST" || !/\/api\/conversations\/[^/]+\/turns$/.test(request.url())) {
      return;
    }
    postedTurns.push(JSON.parse(request.postData() ?? "{}") as Record<string, unknown>);
  });

  try {
    await page.goto("/research");
    const initialUrl = page.url();
    await page.getByRole("button", { name: "New research" }).first().click();
    await page.getByLabel("Conversation title").fill(title);
    await page.getByRole("button", { name: "Create conversation" }).click();
    await expect(page.getByRole("heading", { name: title, exact: true })).toBeVisible();
    await expect.poll(() => page.url()).not.toBe(initialUrl);
    await expect(page).toHaveURL(/\/research\/[0-9a-f-]+$/);
    conversationId = decodeURIComponent(new URL(page.url()).pathname.split("/").at(-1) ?? "");

    const researchDate = page.getByLabel("Research date");
    await researchDate.fill("2026-07-01");
    await expect(researchDate).toHaveValue("2026-07-01");
    await page.getByLabel("Ask about customs law").fill(
      "Under subsection 71AAAI(2) of the Customs Act 1901, what must a Collector do when the Department receives a self-assessed clearance declaration together with a cargo report?",
    );
    await page.getByRole("button", { name: "Send" }).click();
    await expect.poll(() => postedTurns[0]).toMatchObject({ as_of: "2026-07-01" });

    const page180Citation = page
      .getByRole("button", { name: /Customs Act 1901.*page 180/i })
      .first();
    await expect(page180Citation).toBeVisible({ timeout: 120_000 });
    const firstAnswer = page.locator("article.message-assistant").first();
    await expect(firstAnswer.getByText("As at 1 July 2026")).toBeVisible();
    await expect(firstAnswer).toContainText(/(?:communicate electronically|electronically communicate)/i);
    await expect(firstAnswer).toContainText("authority under section 71");
    await page180Citation.click();

    await expect(page.getByText(/Page 180 of \d+/)).toBeVisible({ timeout: 60_000 });
    await expect.poll(
      () => page.locator('[aria-label^="PDF page "]').count(),
      { timeout: 60_000 },
    ).toBeGreaterThan(180);
    await expect.poll(
      () => page.getByTestId("quote-highlight").count(),
      { timeout: 60_000 },
    ).toBeGreaterThan(0);
    await expect(page.getByText("C2026C00161", { exact: true })).toBeVisible();
    const firstConversationResponse = await request.get(
      `${liveUrl}/api/conversations/${encodeURIComponent(conversationId)}`,
    );
    expect(firstConversationResponse.ok()).toBe(true);
    const firstConversation = await firstConversationResponse.json() as Record<string, unknown>;
    const codexSessionId = firstConversation.codex_session_id;
    expect(typeof codexSessionId).toBe("string");
    expect((codexSessionId as string).length).toBeGreaterThan(0);

    await page.getByLabel("Ask about customs law").fill(
      "In the same section, what does subsection 71AAAI(1) allow a Collector to communicate, and to whom?",
    );
    await page.getByRole("button", { name: "Send" }).click();
    await expect.poll(() => postedTurns[1]).toMatchObject({ as_of: "2026-07-01" });
    await expect(page.getByTestId("turn-stream")).toHaveCount(1, { timeout: 10_000 });
    await expect(page.getByTestId("turn-stream")).toHaveCount(0, { timeout: 120_000 });
    const assistantMessages = page.locator("article.message-assistant");
    await expect(assistantMessages).toHaveCount(2);
    const followUp = assistantMessages.nth(1);
    await expect(followUp.getByText("As at 1 July 2026")).toBeVisible();
    await expect(followUp).toContainText("authority under section 71");
    await expect(followUp).toContainText("person to whom the advice was given");
    await expect(followUp.getByLabel("Answer citations").getByRole("button").first()).toBeVisible();
    const secondConversationResponse = await request.get(
      `${liveUrl}/api/conversations/${encodeURIComponent(conversationId)}`,
    );
    expect(secondConversationResponse.ok()).toBe(true);
    const secondConversation = await secondConversationResponse.json() as Record<string, unknown>;
    expect(secondConversation.codex_session_id).toBe(codexSessionId);

    await page.getByRole("button", { name: "Conversation actions" }).click();
    await page.getByRole("button", { name: "Delete conversation" }).click();
    const deletion = page.waitForResponse((response) => (
      response.request().method() === "DELETE"
      && response.url().endsWith(`/api/conversations/${conversationId}`)
    ));
    await page.getByRole("button", { name: "Confirm delete" }).click();
    await expect((await deletion).status()).toBe(204);
    await expect(page.getByRole("button", { name: new RegExp(title) })).toHaveCount(0);
    conversationId = null;
  } finally {
    if (liveUrl && conversationId) {
      await request.delete(
        `${liveUrl}/api/conversations/${encodeURIComponent(conversationId)}`,
        { timeout: 10_000 },
      ).catch(() => undefined);
    }
  }
});
