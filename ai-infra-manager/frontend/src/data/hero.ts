import { curvePoints, firstCrossing } from "./forecast";
import type { ForecastEv } from "./types";

/**
 * The three series of the Overview hero chart ("Traffic: now and the next 10 minutes"), built in ONE pure function
 * so the rules are testable (src/data/hero.test.ts):
 *
 *  1. measured traffic  ONLY from the measured request rate (Prometheus 15 s ticks, else the loop's own 30 s
 *                        reading), from the left edge up to Now. Never from forecast fields.
 *  2. forecast          ONLY points strictly to the right of Now, from the latest forecast at or before Now
 *                        (made in the last 2 minutes): a FLAT line at the forecast peak up to the end of that
 *                        forecast's horizon, a dot at the peak time. The full curve (curvePts) is for the
 *                        Forecast page; on the Overview it only times the "run out of room" marker.
 *  3. what we can handle the stepped capacity line across the chart.
 *
 * Whatever is missing is listed in `missing` with the reason, so the chart shows the other series plus a caption
 * instead of one series silently standing in for another.
 */

export interface Pt {
  t: number;
  v: number;
}

export type Fc = (ForecastEv & { t: number }) | null;

export interface HeroIn {
  now: number;
  x0: number;
  horizonMs: number;
  rps: Pt[]; // measured, Prometheus 15 s
  rpsLoop: Pt[]; // measured, the loop's own reading per pass (30 s)
  cap: Pt[]; // what the ready app copies can handle
  forecast: Fc; // latest forecast event received (may be newer or older than now)
  source: "live" | "replay";
  liveNoRequests: boolean; // live: Prometheus answers, app copies up, but no request series at all
}

export interface Missing {
  what: "traffic" | "forecast" | "capacity";
  text: string;
}

export interface HeroOut {
  actual: [number, number | null][];
  gaps: [number, number][];
  useProm: boolean;
  capData: [number, number][];
  capNow: number | null;
  fc: Fc; // the forecast actually used (null when stale / after now)
  forecastKind: "peak" | null; // the Overview always draws the PEAK as a flat line (design 2026-11-24)
  forecastPts: [number, number][]; // the flat peak line, every t > now
  curvePts: [number, number][]; // the full curve right of now when recorded (Forecast page only), else []
  peak: number | null; // conservative peak (what the AI plans with), as in the KPI "Peak in next 10 min"
  peakAt: number | null; // when the peak is expected (null if not recorded or already past)
  // forecast peak above capacity: [time, peak]; time = the curve's first point above capacity when the curve
  // exists, else the peak time
  cross: [number, number] | null;
  missing: Missing[];
}

export const FORECAST_MAX_AGE_MS = 120_000;

/** Insert null where samples are missing (never interpolate) and report the gaps. */
export function withGaps(pts: Pt[], maxGap: number) {
  const out: [number, number | null][] = [];
  const gaps: [number, number][] = [];
  for (let i = 0; i < pts.length; i++) {
    if (i > 0 && pts[i].t - pts[i - 1].t > maxGap) {
      out.push([pts[i - 1].t + 1, null]);
      gaps.push([pts[i - 1].t, pts[i].t]);
    }
    out.push([pts[i].t, pts[i].v]);
  }
  return { data: out, gaps };
}

function forecastWhy(f: Fc, source: HeroIn["source"], now: number): string {
  if (!f || f.t > now || now - f.t >= FORECAST_MAX_AGE_MS)
    return source === "live"
      ? "No forecast — the AI loop has not run a check in the last 2 minutes"
      : "No forecast recorded at this moment";
  const why = f.why ?? "";
  const m = /(\d+) of (\d+) min/.exec(why);
  if (/compressed day/.test(why))
    return m
      ? `No forecast yet — the loop needs ${m[2]} min of traffic history (has ${m[1]})`
      : "No forecast yet — the loop needs one compressed day (60 min) of traffic history";
  if (/below the range/.test(why)) return "No forecast — the past hour's traffic was too low for the model";
  if (/not fresh/.test(why)) return "No forecast — the traffic data was not fresh";
  return why ? `No forecast — ${why.replace(/: no forecast, reactive only$/, "")}` : "No forecast at this moment";
}

export function buildHero(i: HeroIn): HeroOut {
  const { now, x0 } = i;
  const missing: Missing[] = [];

  // 1. measured traffic: the measured request-rate arrays only, never t > now
  const useProm = i.rps.length > 0;
  const src = (useProm ? i.rps : i.rpsLoop).filter((p) => p.t >= x0 - 60_000 && p.t <= now);
  const { data: actual, gaps } = withGaps(src, useProm ? 45_000 : 75_000);
  if (!actual.length)
    missing.push({
      what: "traffic",
      text:
        i.source === "live" && i.liveNoRequests
          ? "No measured traffic — no requests reached the app in the last 30 minutes (no test traffic running)"
          : "No measured traffic in this window",
    });

  // 3. what we can handle (stepped, carried across the chart)
  const capPts = i.cap.filter((p) => p.t <= now);
  const capData: [number, number][] = [];
  const before = [...capPts].reverse().find((p) => p.t < x0);
  if (before) capData.push([x0, before.v]);
  for (const p of capPts) if (p.t >= x0) capData.push([p.t, p.v]);
  if (capData.length) capData.push([now + i.horizonMs, capData[capData.length - 1][1]]);
  const capNow = capData.length ? capData[capData.length - 1][1] : null;
  if (!capData.length) missing.push({ what: "capacity", text: "No capacity line — no ready app-copy count recorded yet" });

  // 2. forecast: latest at or before now, made in the last 2 minutes; points strictly right of now
  const f = i.forecast && i.forecast.t <= now && now - i.forecast.t < FORECAST_MAX_AGE_MS ? i.forecast : null;
  let forecastKind: HeroOut["forecastKind"] = null;
  let forecastPts: [number, number][] = [];
  let curvePts: [number, number][] = [];
  let peak: number | null = null;
  let peakAt: number | null = null;
  let cross: [number, number] | null = null;
  if (f?.usable) {
    const end = f.madeAt ? Date.parse(f.madeAt) + (f.horizonS ?? i.horizonMs / 1000) * 1000 : now + i.horizonMs;
    curvePts = (curvePoints(f) ?? []).filter(([t]) => t > now);
    peak = f.peakConservative ?? f.peak;
    const pAt = f.peakInS !== null && f.madeAt ? Date.parse(f.madeAt) + f.peakInS * 1000 : null;
    peakAt = pAt !== null && pAt > now ? pAt : null;
    if (peak !== null && end > now) {
      forecastKind = "peak";
      forecastPts = [[now + 1, peak], [end, peak]]; // flat, strictly right of now
      if (capNow !== null && peak > capNow) {
        const first = firstCrossing(curvePts, capNow);
        const at = first ? first[0] : peakAt;
        if (at !== null) cross = [at, peak];
      }
    }
  }
  if (!forecastKind) missing.push({ what: "forecast", text: forecastWhy(i.forecast, i.source, now) });
  return { actual, gaps, useProm, capData, capNow, fc: f, forecastKind, forecastPts, curvePts, peak, peakAt, cross, missing };
}
