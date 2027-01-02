import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { computeTokenIntensity, type MergedWindow } from "./claude-code.ts";
import { explainUsage, shortDateTime } from "./claude-code-explain.ts";

const DAY = 86_400_000;
const now = new Date("2027-01-02T12:36:00+00:00").getTime();
const resetsAt = "2027-01-08T11:00:00+00:00";

const win = (overrides: Partial<MergedWindow> = {}): MergedWindow => ({
  name: "seven_day",
  status: null,
  utilization: 0.01,
  resets_at: resetsAt,
  seen_at: "2027-01-02T12:36:00+00:00",
  source: "statusline",
  host: "luke",
  ...overrides,
});

const buckets = [{ bucket_start: "2027-01-02T10:00:00+00:00", tok_in: 2_000_000, tok_out: 800_000 }];
const todayStart = new Date("2027-01-02T00:00:00+00:00").getTime();
const textOf = (e: ReturnType<typeof explainUsage>) =>
  [e?.summary, ...(e?.sections ?? []).flatMap((s) => [s.title, ...s.items.map((i) => `${i.term}: ${i.text}`)])].join("\n");

describe("explainUsage", () => {
  it("explains an under-used week with the card's own figures", () => {
    const text = textOf(explainUsage([win()], computeTokenIntensity(buckets, win(), now, todayStart), now));
    assert.match(text, /You've used 1% of this week's allowance\. Steady use would be at about 15% by now, so you have room to use more\./);
    assert.ok(text.includes(`started on ${shortDateTime(new Date(resetsAt).getTime() - 7 * DAY)} and resets on`));
    assert.match(text, /−14 pts · room for more: You're 14 percentage points below even pace\./);
    assert.match(text, /99% left and 5\.9 days to use it in, which is 16\.7% a day\..*14\.3% a day, so you can go at about 1\.2×/);
    assert.match(text, /3\.7K tok\/min avg \(2\.8M tok\)/);
    assert.match(text, /Target shown once 2% of the week is used/);
  });

  it("warns when usage is ahead of pace, and gives the token target", () => {
    const w = win({ utilization: 0.5 });
    const text = textOf(explainUsage([w], computeTokenIntensity(buckets, w, now, todayStart), now));
    assert.match(text, /on course to run out before it resets/);
    assert.match(text, /35 percentage points above even pace/);
    assert.match(text, /need to keep to about 0\.6× the even pace/);
    assert.match(text, /tok\/min to finish at 100%: .*today's average\./);
    assert.match(text, /~56K tokens per 1%: .*recorded this week/);
    assert.doesNotMatch(text, /Target shown once/);
  });

  it("names the previous week when the rates come from it", () => {
    const previous = { resets_at: "2027-01-01T11:00:00+00:00", utilization: 0.1, tokens: 14_000_000 };
    const text = textOf(explainUsage([win()], computeTokenIntensity(buckets, win(), now, todayStart, previous), now));
    assert.match(text, /~1\.4M tokens per 1%: .*It comes from the week to 1 Jan at .*until 2% of this week is used/);
  });

  it("leads with a reached limit and gives no budget for it", () => {
    const fiveHour = win({ name: "five_hour", utilization: 1, resets_at: "2027-01-02T13:36:00+00:00" });
    const e = explainUsage([fiveHour, win()], null, now);
    assert.match(e!.summary!, /^You've reached the limit of the 5-hour window allowance\./);
    assert.deepEqual(e!.sections.map((s) => s.title), ["5-hour window", "7-day window"]);
    assert.match(e!.sections[0].items.at(-1)!.text, /It resets in 1 hour\./);
  });

  it("leaves out windows that have reset or have no percentage", () => {
    const reset = win({ resets_at: "2027-01-02T11:00:00+00:00" });
    assert.equal(explainUsage([reset, win({ name: "five_hour", utilization: null })], null, now), null);
  });
});
