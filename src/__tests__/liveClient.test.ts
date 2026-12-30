import { afterEach, describe, expect, it, vi } from "vitest";
import { DEFAULT_LIVE_ACCOUNT_ID, liveApi } from "../services/api/liveClient";

describe("Phase 6 liveApi client", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("calls killAll endpoint with account_id cleanly", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ kill_switch_active: true, node_notified: true, local_records_canceled: 0 }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const res = await liveApi.killAll({ account_id: DEFAULT_LIVE_ACCOUNT_ID });
    expect(res.kill_switch_active).toBe(true);
    expect(res.node_notified).toBe(true);
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain("/api/live/kill-all");
  });
});
