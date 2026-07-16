import { afterEach, describe, expect, it, vi } from "vitest";

import { HttpResearchApi } from "./api";

describe("HttpResearchApi", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("posts the structured research date when it creates a turn", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    fetchMock.mockResolvedValue(new Response(JSON.stringify({
      id: "turn-1",
      conversation_id: "conversation-1",
      state: "running",
      child_pid: null,
      error: null,
      as_of: "2026-07-01",
      created_at: "2026-07-17T00:00:01Z",
      updated_at: "2026-07-17T00:00:01Z",
    }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }));
    vi.stubGlobal("fetch", fetchMock);

    const api = new HttpResearchApi();
    await api.createTurn("conversation-1", "What law applied?", "2026-07-01");

    expect(fetchMock).toHaveBeenCalledOnce();
    const [, request] = fetchMock.mock.calls[0];
    expect(request).toMatchObject({
      method: "POST",
      body: JSON.stringify({ question: "What law applied?", as_of: "2026-07-01" }),
    });
  });
});
