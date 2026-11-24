// Hero chart rules (bug report 2026-11-24): the measured series comes ONLY from the measured request rate, forecast
// points are ALL strictly right of Now, and a missing series is reported, never replaced by another one.
// Run: npm test   (vitest; excluded from the app's tsc build)
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { buildHero, type HeroIn } from "./hero";
import type { ForecastEv } from "./types";

const NOW = Date.parse("2026-11-19T23:05:00Z");
const S = 1000;

function fc(over: Partial<ForecastEv> = {}, ageS = 20): ForecastEv & { t: number } {
  const madeAt = new Date(NOW - ageS * S).toISOString();
  return {
    usable: true, trusted: true, model: "seasonal_naive", horizonS: 600, madeAt, peak: 999, peakConservative: 990,
    peakInS: 300, why: null, errorRatio: 1, rpsNow: 50, valMaeAtPeak: 9,
    // values that never occur in the measured series, so any leak is visible
    curve: Array.from({ length: 40 }, (_, i) => 900 + i), curveStepS: 15, curveSource: "recomputed_offline",
    ...over, t: NOW - ageS * S,
  };
}

function input(over: Partial<HeroIn> = {}): HeroIn {
  const rps = Array.from({ length: 120 }, (_, i) => ({ t: NOW - (119 - i) * 15 * S, v: 40 + (i % 7) }));
  return {
    now: NOW, x0: NOW - 30 * 60 * S, horizonMs: 600 * S, rps, rpsLoop: [], cap: [{ t: NOW - 3600 * S, v: 210.8 }],
    forecast: fc(), source: "replay", liveNoRequests: false, ...over,
  };
}

describe("measured traffic series", () => {
  it("comes only from the measured request rate, never from forecast fields", () => {
    const i = input();
    const h = buildHero(i);
    const measured = new Set(i.rps.map((p) => `${p.t}:${p.v}`));
    const drawn = h.actual.filter(([, v]) => v !== null);
    expect(drawn.length).toBeGreaterThan(0);
    for (const [t, v] of drawn) expect(measured.has(`${t}:${v}`)).toBe(true);
    for (const [t] of h.actual) expect(t).toBeLessThanOrEqual(NOW);
    expect(drawn.some(([, v]) => (v as number) >= 900)).toBe(false); // no forecast value leaked in
  });

  it("stays empty (and is reported) when nothing was measured, even with a forecast", () => {
    const h = buildHero(input({ rps: [], rpsLoop: [] }));
    expect(h.actual).toEqual([]);
    expect(h.forecastKind).toBe("curve");
    expect(h.missing.map((m) => m.what)).toEqual(["traffic"]);
  });

  it("live with no requests says why", () => {
    const h = buildHero(input({ rps: [], rpsLoop: [], source: "live", liveNoRequests: true, forecast: null }));
    expect(h.missing.find((m) => m.what === "traffic")!.text).toMatch(/no requests reached the app/);
  });
});

describe("forecast series", () => {
  it("has every point strictly right of Now, even when the curve was made before Now", () => {
    const h = buildHero(input({ forecast: fc({}, 100) })); // made 100 s ago: its first 6 points are in the past
    expect(h.forecastKind).toBe("curve");
    expect(h.forecastPts.length).toBe(40 - 6);
    for (const [t] of h.forecastPts) expect(t).toBeGreaterThan(NOW);
  });

  it("peak-only fallback is also right of Now and ends with the forecast's horizon", () => {
    const h = buildHero(input({ forecast: fc({ curve: undefined, curveSource: undefined }, 60) }));
    expect(h.forecastKind).toBe("peak");
    for (const [t] of h.forecastPts) expect(t).toBeGreaterThan(NOW);
    expect(h.forecastPts[1][0]).toBe(NOW - 60 * S + 600 * S);
  });

  it("is not drawn from a forecast made after Now or older than 2 minutes, and the caption says why", () => {
    expect(buildHero(input({ forecast: fc({}, -30) })).forecastKind).toBeNull();
    const live = buildHero(input({ forecast: fc({}, 200), source: "live" }));
    expect(live.forecastKind).toBeNull();
    expect(live.missing.find((m) => m.what === "forecast")!.text).toMatch(/has not run a check in the last 2 minutes/);
  });

  it("explains a learning forecaster in plain words", () => {
    const f = fc({ usable: false, why: "less than one compressed day of history (153 of 240 samples, 38 of 60 min): no forecast, reactive only" });
    const h = buildHero(input({ forecast: f }));
    expect(h.missing.find((m) => m.what === "forecast")!.text).toBe("No forecast yet — the loop needs 60 min of traffic history (has 38)");
  });
});

describe("capacity series", () => {
  it("spans the whole chart and is reported when missing", () => {
    const h = buildHero(input());
    expect(h.capData[0][0]).toBe(NOW - 30 * 60 * S);
    expect(h.capData[h.capData.length - 1][0]).toBe(NOW + 600 * S);
    expect(buildHero(input({ cap: [] })).missing.map((m) => m.what)).toEqual(["capacity"]);
  });
});

describe("the real Day 7 replay", () => {
  it("draws the recorded Prometheus request rate as the measured line and the recomputed curve right of Now", () => {
    const rep = JSON.parse(readFileSync(new URL("../../../experiments/replays/day7_forecast_scaleup.json", import.meta.url), "utf8"));
    const t0 = Date.parse(rep.meta.start);
    const now = t0 + 1200 * S;
    const ticks = rep.events.filter((e: { type: string; data: { source?: string; rps?: number | null } }) =>
      e.type === "metrics.tick" && e.data.source === "prometheus" && e.data.rps != null && Date.parse((e as unknown as { ts: string }).ts) <= now);
    const rps = ticks.map((e: { ts: string; data: { rps: number } }) => ({ t: Date.parse(e.ts), v: e.data.rps }));
    const fcs = rep.events.filter((e: { type: string; ts: string }) => e.type === "forecast.updated" && Date.parse(e.ts) <= now);
    const last = fcs[fcs.length - 1];
    const h = buildHero({ now, x0: Math.max(now - 30 * 60 * S, t0), horizonMs: 600 * S, rps, rpsLoop: [],
                          cap: [{ t: t0, v: 210.8 }], forecast: { ...last.data, t: Date.parse(last.ts) }, source: "replay", liveNoRequests: false });
    const drawn = h.actual.filter(([, v]) => v !== null);
    expect(drawn.length).toBe(rps.filter((p: { t: number }) => p.t >= t0 - 60_000).length);
    expect(drawn.map(([, v]) => v)).toEqual(rps.map((p: { v: number }) => p.v));
    expect(h.forecastKind).toBe("curve");
    for (const [t] of h.forecastPts) expect(t).toBeGreaterThan(now);
    expect(h.missing).toEqual([]);
  });
});
