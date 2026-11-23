import type { ForecastEv } from "./types";

/** The forecaster's full curve as [time, req/s] points (one per curveStepS after madeAt), or null when only the
 *  peak was recorded (passes before 2026-11-24 that were not recomputed offline). */
export function curvePoints(f: (ForecastEv & { t: number }) | null): [number, number][] | null {
  if (!f?.usable || !f.curve?.length || !f.madeAt) return null;
  const t0 = Date.parse(f.madeAt);
  const step = (f.curveStepS ?? 15) * 1000;
  return f.curve.map((v, i) => [t0 + (i + 1) * step, v]);
}

/** First point of the curve above the capacity (the true first crossing), or null. */
export function firstCrossing(pts: [number, number][] | null, cap: number | null, after = -Infinity): [number, number] | null {
  if (!pts || cap === null) return null;
  return pts.find(([t, v]) => t > after && v > cap) ?? null;
}

export const CURVE_SOURCE: Record<string, string> = {
  recorded: "forecast curve recorded by the loop",
  recomputed_offline: "forecast recomputed offline with the live forecaster",
};
