import type { ActionRow, Pass } from "./types";

/** One chart row per recorded pass. Only recorded values; missing = null (never filled in). */
export interface Point {
  t: number; // epoch ms
  rps: number | null;
  rps5: number | null;
  p95: number | null; // ms
  pods: number | null;
  podsReady: number | null;
  workers: number | null;
  joining: number | null;
  usd: number | null;
  fcPeak: number | null;
  fcCons: number | null;
  anomaly: number | null;
  decideMs: number | null;
  passMs: number | null;
  action: string | null;
  proactive: boolean;
}

const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

export function toSeries(passes: Pass[]): Point[] {
  return passes.map((p) => {
    const s = p.summary;
    const f = s?.monitoring?.forecast;
    const p95 = num(s?.demand?.p95);
    return {
      t: new Date(p.ts).getTime(),
      rps: num(s?.demand?.rps_1m),
      rps5: num(s?.demand?.rps_5m),
      p95: p95 === null ? null : Math.round(p95 * 1000),
      pods: num(s?.state?.replicas_spec),
      podsReady: num(s?.state?.replicas_available),
      workers: num(s?.state?.workers_ready),
      joining: num(s?.state?.workers_joining),
      usd: num(s?.cost?.usd_per_hour),
      fcPeak: f?.usable ? num(f.rps_peak) : null,
      fcCons: f?.usable ? num(f.demand_peak_conservative) : null,
      anomaly: num(s?.monitoring?.anomaly?.score),
      decideMs: num(p.decide_ms),
      passMs: num(p.pass_ms),
      action: s?.decision?.action && s.decision.action !== "wait" ? s.decision.action : null,
      proactive: !!s?.scaling?.proactive,
    };
  });
}

export const SLA_MS = 300;

export function slaSeconds(points: Point[]): number {
  // seconds with p95 above the SLA, counted per pass interval (as recorded by the loop)
  let s = 0;
  for (let i = 1; i < points.length; i++) {
    const p = points[i];
    if (p.p95 !== null && p.p95 > SLA_MS) s += (p.t - points[i - 1].t) / 1000;
  }
  return Math.round(s);
}

export function executed(actions: ActionRow[]) {
  return actions.filter((a) => a.status === "success" || a.status === "rolled_back" || a.status === "pending");
}

export const fmtTime = (t: number | string | Date) =>
  new Date(t).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: "UTC" });

export const fmtShort = (t: number) =>
  new Date(t).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "UTC" });

export const fmt = (v: number | null | undefined, digits = 0, unit = "") =>
  v === null || v === undefined || !Number.isFinite(v) ? "—" : `${v.toFixed(digits)}${unit}`;

export function paramText(p: Record<string, unknown> | undefined): string {
  if (!p) return "";
  return Object.entries(p)
    .map(([k, v]) => `${k}=${String(v)}`)
    .join(" ");
}
