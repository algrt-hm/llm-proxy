import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  computeTokenIntensity,
  computeWindowPace,
  formatPaceBadge,
  formatPaceDetail,
  formatTokenIntensityLine,
  formatWindowPill,
  isProxyLimitRejected,
  mergeUsageWindows,
  windowTone,
  type MergedWindow,
} from "./claude-code.ts";
import type { ClaudeCodeStatus, ClaudeCodeStatusline, ClaudeCodeTokenBucket } from "./types.ts";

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

describe("computeWindowPace", () => {
  const baseWin = (overrides: Partial<MergedWindow>): MergedWindow => ({
    name: "seven_day",
    status: null,
    utilization: 0.22,
    resets_at: "2026-12-28T11:00:00+00:00",
    seen_at: "2026-12-24T23:00:00+00:00",
    source: "statusline",
    host: "luke",
    ...overrides,
  });

  it("reports under-pace with daily available budget mid-week", () => {
    const now = new Date("2026-12-24T23:00:00+00:00").getTime(); // 3.5d left => 50% elapsed
    const pace = computeWindowPace(baseWin({ utilization: 0.22 }), now);
    assert.ok(pace);
    assert.equal(pace.status, "under");
    assert.ok(Math.abs(pace.elapsed - 0.5) < 1e-6);
    assert.equal(formatPaceBadge(pace), "−28 pts · room for more");
    assert.equal(formatPaceDetail(pace), "22.3%/day available (vs 14.3%/day even · 1.6×) · 3.5d left");
  });

  it("reports over-pace with reduced remaining daily budget", () => {
    const now = new Date("2026-12-24T06:12:00+00:00").getTime(); // 4.2d left => 40% elapsed
    const pace = computeWindowPace(baseWin({ utilization: 0.65 }), now);
    assert.ok(pace);
    assert.equal(pace.status, "over");
    assert.equal(formatPaceBadge(pace), "+25 pts · ease off");
    assert.equal(formatPaceDetail(pace), "8.3%/day left (vs 14.3%/day even · 0.6×) · 4.2d left");
  });

  it("switches to total remaining percent when under 1 day remains on 7-day window", () => {
    const now = new Date("2026-12-24T16:30:00+00:00").getTime();
    const pace = computeWindowPace(
      baseWin({ utilization: 0.07, resets_at: "2026-12-25T11:00:00+00:00" }),
      now
    );
    assert.ok(pace);
    assert.equal(pace.status, "under");
    assert.equal(pace.budgetPerUnit, null);
    assert.equal(formatPaceBadge(pace), "−82 pts · room for more");
    assert.equal(formatPaceDetail(pace), "93% left over 18.5h (even pace is 14.3%/day)");
  });

  it("computes hourly pace for five_hour window and flags at_limit when rejected", () => {
    const now = new Date("2026-12-24T16:00:00+00:00").getTime();
    const pace = computeWindowPace(
      baseWin({ name: "five_hour", utilization: 0.6, resets_at: "2026-12-24T19:30:00+00:00" }), // 3.5h left => 30% elapsed
      now
    );
    assert.ok(pace);
    assert.equal(pace.unit, "h");
    assert.equal(pace.status, "over");
    assert.equal(formatPaceBadge(pace), "+30 pts · ease off");
    assert.equal(formatPaceDetail(pace), "11.4%/h left (vs 20%/h even · 0.6×) · 3.5h left");

    const rejected = computeWindowPace(
      baseWin({ name: "five_hour", status: "rejected", utilization: 0.97, resets_at: "2026-12-24T19:30:00+00:00" }),
      now
    );
    assert.ok(rejected);
    assert.equal(rejected.status, "at_limit");
    assert.equal(formatPaceBadge(rejected), "at limit");
  });

  it("returns null for reset, unknown-duration, or null-utilization windows", () => {
    const now = new Date("2026-12-29T00:00:00+00:00").getTime();
    assert.equal(computeWindowPace(baseWin({}), now), null);
    assert.equal(computeWindowPace(baseWin({ name: "overage" }), new Date("2026-12-24T23:00:00+00:00").getTime()), null);
    assert.equal(computeWindowPace(baseWin({ utilization: null }), new Date("2026-12-24T23:00:00+00:00").getTime()), null);
  });
});

describe("computeTokenIntensity", () => {
  const sevenDayWin = (overrides: Partial<MergedWindow> = {}): MergedWindow => ({
    name: "seven_day",
    status: null,
    utilization: 0.25,
    resets_at: "2026-12-28T00:00:00+00:00",
    seen_at: "2026-12-24T12:00:00+00:00",
    source: "statusline",
    host: "luke",
    ...overrides,
  });

  it("computes daily tok/min and implied intensity multiplier to reach 100% and even pace", () => {
    const now = new Date("2026-12-24T12:00:00+00:00").getTime(); // 720 min today; 3.5d (5040m) left in 7d window
    const todayStart = new Date("2026-12-24T00:00:00+00:00").getTime();
    const buckets: ClaudeCodeTokenBucket[] = [
      // Earlier in this 7d window (Dec 22)
      { bucket_start: "2026-12-22T10:00:00+00:00", tok_in: 600_000, tok_out: 184_000 },
      // Today (216,000 tok over 720m = 300 tok/min; total in window = 1,000,000 tok for 25% => 40K/1%)
      { bucket_start: "2026-12-24T09:00:00+00:00", tok_in: 180_000, tok_out: 36_000 },
    ];

    const ti = computeTokenIntensity(buckets, sevenDayWin(), now, todayStart);
    assert.ok(ti);
    assert.equal(ti.tokensToday, 216_000);
    assert.equal(ti.todayTokPerMin, 300);
    assert.equal(ti.tokensInWindow, 1_000_000);
    assert.equal(ti.tokPerPct, 40_000);
    // Remaining 75% = 3,000,000 tok / 5040 min ≈ 595.2 tok/min => ~2.0x today
    assert.ok(ti.targetTokPerMin && Math.abs(ti.targetTokPerMin - 595.238) < 1);
    assert.ok(ti.targetMultiplierVsToday && Math.abs(ti.targetMultiplierVsToday - 1.984) < 0.01);
    // Even pace = 4,000,000 tok / 10080 min ≈ 396.8 tok/min => ~1.3x today
    assert.ok(ti.evenTokPerMin && Math.abs(ti.evenTokPerMin - 396.825) < 1);
    const line = formatTokenIntensityLine(ti);
    assert.match(line, /^Today: 300 tok\/min avg \(216K tok\)/);
    assert.match(line, /~595 tok\/min to finish at 100% \(2× \(\+98%\) today\)/);
    assert.match(line, /~397 tok\/min even pace \(1\.3× \(\+32%\)\)/);
  });

  it("hides target rate in the final hour and handles uncalibrated or zero-today states cleanly", () => {
    const todayStart = new Date("2026-12-24T00:00:00+00:00").getTime();
    const buckets: ClaudeCodeTokenBucket[] = [
      { bucket_start: "2026-12-23T12:00:00+00:00", tok_in: 500_000, tok_out: 100_000 },
    ];
    // Final 30m before reset, 0 tokens today.
    const nearReset = new Date("2026-12-24T10:30:00+00:00").getTime();
    const ti = computeTokenIntensity(
      buckets,
      sevenDayWin({ resets_at: "2026-12-24T11:00:00+00:00", utilization: 0.1 }),
      nearReset,
      todayStart
    );
    assert.ok(ti);
    assert.equal(ti.todayTokPerMin, 0);
    assert.equal(ti.targetTokPerMin, null);
    assert.equal(ti.evenMultiplierVsToday, null);
    assert.ok(ti.evenTokPerMin !== null);

    // Uncalibrated (< 2% used).
    const uncal = computeTokenIntensity(
      buckets,
      sevenDayWin({ resets_at: "2026-12-28T00:00:00+00:00", utilization: 0.01 }),
      new Date("2026-12-24T12:00:00+00:00").getTime(),
      todayStart
    );
    assert.ok(uncal);
    assert.equal(uncal.tokPerPct, null);
    assert.match(formatTokenIntensityLine(uncal), / · target shown once 2% of the week is used \(now 1%\)$/);
  });

  it("uses the previous week's tokens per 1% until this week reaches 2%", () => {
    const now = new Date("2026-12-22T00:00:00+00:00").getTime(); // 1 of 7 days elapsed, 8640 min left
    const todayStart = new Date("2026-12-21T12:00:00+00:00").getTime();
    const buckets: ClaudeCodeTokenBucket[] = [
      { bucket_start: "2026-12-21T12:00:00+00:00", tok_in: 60_000, tok_out: 12_000 },
    ];
    const previous = { resets_at: "2026-12-21T00:00:00+00:00", utilization: 0.5, tokens: 5_000_000 };

    const ti = computeTokenIntensity(buckets, sevenDayWin({ utilization: 0.01 }), now, todayStart, previous);
    assert.ok(ti);
    assert.equal(ti.tokPerPct, 100_000);
    assert.equal(ti.calibratedFrom, previous);
    // 99% left = 9.9M tok / 8640 min; even pace = 10M / 10080 min.
    assert.ok(ti.targetTokPerMin && Math.abs(ti.targetTokPerMin - 1145.83) < 1);
    assert.ok(ti.evenTokPerMin && Math.abs(ti.evenTokPerMin - 992.06) < 1);
    const line = formatTokenIntensityLine(ti);
    assert.match(line, /estimated from the week to 21 Dec$/);
    assert.doesNotMatch(line, /target shown once/);

    // Straight after the reset: 0% used and no tokens yet.
    const fresh = computeTokenIntensity([buckets[0]], sevenDayWin({ utilization: 0 }), now, now, previous);
    assert.equal(fresh?.tokPerPct, 100_000);

    // From 2% this week's own figures take over.
    const own = computeTokenIntensity(buckets, sevenDayWin({ utilization: 0.02 }), now, todayStart, previous);
    assert.equal(own?.tokPerPct, 36_000);
    assert.equal(own?.calibratedFrom, null);

    // A previous week with no recorded tokens can't calibrate anything.
    const empty = computeTokenIntensity(buckets, sevenDayWin({ utilization: 0.01 }), now, todayStart, { ...previous, tokens: 0 });
    assert.equal(empty?.tokPerPct, null);
  });
});
