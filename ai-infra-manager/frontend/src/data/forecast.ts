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

const MODEL_NAME: Record<string, string> = { lstm_night3: "LSTM", seasonal_naive: "seasonal naive" };

/** Caption for where the drawn curve comes from, with the real largest peak difference for offline recomputes. */
export function curveCaption(f: ForecastEv | null): string | null {
  if (!f?.curve?.length || !f.curveSource) return null;
  if (f.curveSource === "recorded") return "forecast curve recorded by the loop";
  const m = MODEL_NAME[f.curveModel ?? f.model ?? ""] ?? f.curveModel ?? f.model ?? "model not recorded";
  const d = f.curveMaxDiffRps;
  if (d === undefined || d === null) return `forecast recomputed offline (${m})`;
  return d === 0
    ? `forecast recomputed offline with the live forecaster (${m}, same peaks as recorded)`
    : `forecast recomputed offline (${m}, within ${d} req/s of the recorded value)`;
}
