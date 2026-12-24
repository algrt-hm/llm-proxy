import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  formatWindowPill,
  isProxyLimitRejected,
  mergeUsageWindows,
  windowTone,
} from "./claude-code.ts";
import type { ClaudeCodeStatus, ClaudeCodeStatusline } from "./types.ts";

describe("mergeUsageWindows", () => {
  it("preserves proxy rejected status when a newer statusline reading arrives for the same window", () => {
    const status: ClaudeCodeStatus = {
      rate_limit: {
        status: "rejected",
        type: "five_hour",
        resets_at: "2026-12-24T20:00:00+00:00",
        utilization: null,
        overage_status: null,
        seen_at: "2026-12-24T16:00:00+00:00",
        windows: {
          five_hour: {
            status: "rejected",
            utilization: null,
            resets_at: "2026-12-24T20:00:00+00:00",
          },
        },
      },
    };
    const statusline: ClaudeCodeStatusline = {
      seen_at: "2026-12-24T16:01:00+00:00",
      host: "luke",
      windows: {
        five_hour: {
          utilization: 0.97,
          resets_at: "2026-12-24T20:00:00+00:00",
          seen_at: "2026-12-24T16:01:00+00:00",
          host: "luke",
        },
      },
    };

    const [win] = mergeUsageWindows(status, statusline);
    assert.equal(win.name, "five_hour");
    assert.equal(win.source, "statusline");
    assert.equal(win.utilization, 0.97);
    assert.equal(win.status, "rejected");
    assert.equal(windowTone(win.status, win.utilization), "red");
    assert.equal(formatWindowPill(win.status, win.utilization), "97% used · rejected");
  });

  it("preserves statusline utilization when a newer proxy reading has null utilization in the same window", () => {
    const status: ClaudeCodeStatus = {
      rate_limit: {
        status: "allowed",
        type: "five_hour",
        resets_at: "2026-12-24T20:00:00+00:00",
        utilization: null,
        overage_status: null,
        seen_at: "2026-12-24T16:05:00+00:00",
        windows: {
          five_hour: {
            status: "allowed",
            utilization: null,
            resets_at: "2026-12-24T20:00:00+00:00",
          },
        },
      },
    };
    const statusline: ClaudeCodeStatusline = {
      seen_at: "2026-12-24T16:01:00+00:00",
      host: "luke",
      windows: {
        five_hour: {
          utilization: 0.62,
          resets_at: "2026-12-24T20:00:00+00:00",
          seen_at: "2026-12-24T16:01:00+00:00",
          host: "luke",
        },
      },
    };

    const [win] = mergeUsageWindows(status, statusline);
    assert.equal(win.source, "proxy");
    assert.equal(win.utilization, 0.62);
    assert.equal(win.status, "allowed");
    assert.equal(windowTone(win.status, win.utilization), "green");
    assert.equal(formatWindowPill(win.status, win.utilization), "62% used");
  });

  it("replaces whole across a window reset so old rejections do not leak into the new window", () => {
    const status: ClaudeCodeStatus = {
      rate_limit: {
        status: "rejected",
        type: "five_hour",
        resets_at: "2026-12-24T20:00:00+00:00",
        utilization: 1.0,
        overage_status: null,
        seen_at: "2026-12-24T19:55:00+00:00",
        windows: {
          five_hour: {
            status: "rejected",
            utilization: 1.0,
            resets_at: "2026-12-24T20:00:00+00:00",
          },
        },
      },
    };
    const statusline: ClaudeCodeStatusline = {
      seen_at: "2026-12-24T20:05:00+00:00",
      host: "luke",
      windows: {
        five_hour: {
          utilization: 0.04,
          resets_at: "2026-12-25T01:00:00+00:00",
          seen_at: "2026-12-24T20:05:00+00:00",
          host: "luke",
        },
      },
    };

    const [win] = mergeUsageWindows(status, statusline);
    assert.equal(win.utilization, 0.04);
    assert.equal(win.status, null);
    assert.equal(windowTone(win.status, win.utilization), "green");
    assert.equal(formatWindowPill(win.status, win.utilization), "4% used");
  });
});

describe("formatWindowPill & isProxyLimitRejected", () => {
  it("shows allowed_warning alongside percentage", () => {
    assert.equal(formatWindowPill("allowed_warning", 0.85), "85% used · allowed_warning");
    assert.equal(windowTone("allowed_warning", 0.7), "amber");
  });

  it("flags an active proxy rejection even when windows exist, and clears once reset passes", () => {
    const status: ClaudeCodeStatus = {
      rate_limit: {
        status: "rejected",
        type: "five_hour",
        resets_at: "2026-12-24T20:00:00+00:00",
        utilization: null,
        overage_status: null,
        seen_at: "2026-12-24T16:00:00+00:00",
        windows: {
          five_hour: { status: "rejected", utilization: null, resets_at: "2026-12-24T20:00:00+00:00" },
        },
      },
    };
    const beforeReset = new Date("2026-12-24T19:00:00+00:00").getTime();
    const afterReset = new Date("2026-12-24T20:00:01+00:00").getTime();
    assert.equal(isProxyLimitRejected(status, beforeReset), true);
    assert.equal(isProxyLimitRejected(status, afterReset), false);
  });
});
