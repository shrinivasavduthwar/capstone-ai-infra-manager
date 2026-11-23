import { useShallow } from "zustand/react/shallow";
import { useStore, valueAt, type DecisionState } from "./store";

export type BannerState = "healthy" | "acting" | "attention" | "critical" | "offline" | "connecting";

const ACTING: Record<string, string> = {
  pods_up: "The AI is adding capacity for a traffic rise",
  node_up: "The AI is adding a machine for a traffic rise",
  pods_down: "The AI is removing spare app copies",
  node_down: "The AI is removing a spare machine",
  rollback: "The AI is rolling back a bad version",
  restart_pod: "The AI is restarting a failed app copy",
  replace_node: "The AI is replacing a machine that stopped responding",
  block_ip: "The AI is blocking an attack",
};

export function humanFailure(f: string): string {
  const typ = f.split(" ")[1] ?? f;
  return (
    {
      crash_loop: "an app copy keeps crashing",
      oom_killed: "an app copy is running out of memory",
      image_pull: "a new version cannot be downloaded",
      node_not_ready: "a machine stopped responding",
      evicted: "an app copy was evicted (disk full)",
      replica_dip: "fewer app copies are ready than wanted",
      high_latency: "response time is high",
      missing_node: "a requested machine has not joined",
    } as Record<string, string>
  )[typ] ?? typ.replace(/_/g, " ");
}

/** Current measured values at the data clock: Prometheus when fresh (60 s), else the newest loop pass. */
export function useNow() {
  return useStore(useShallow((s) => {
    const t = s.clock;
    const fresh = (pts: { t: number }[]) => pts.length > 0 && pts[pts.length - 1].t >= t - 60_000;
    const rps = fresh(s.rps) ? valueAt(s.rps, t) : valueAt(s.rpsLoop, t);
    const p95 = fresh(s.p95) ? valueAt(s.p95, t) : valueAt(s.p95Loop, t);
    return { rps, p95, rpsSource: fresh(s.rps) ? "prometheus" : s.rpsLoop.length ? "loop" : null };
  }));
}

export function activeDecision(ds: DecisionState[], clock: number): DecisionState | null {
  for (let i = ds.length - 1; i >= 0; i--) {
    const x = ds[i];
    if (clock - x.t > 10 * 60_000) break;
    if (x.executing && !x.verified) return x;
  }
  return null;
}

export function useBanner() {
  return useStore(useShallow((s) => {
    const sla = s.config?.sla_ms ?? null;
    const clock = s.clock;
    if (s.source === "live") {
      if (s.lastRealMsg === null) return { state: (s.conn === "closed" ? "offline" : "connecting") as BannerState, what: null as string | null };
      if (Date.now() - s.lastRealMsg > 90_000) return { state: "offline" as BannerState, what: null };
    }
    const ready = s.loopLatest?.ready ?? s.latest.ready ?? null;
    const errPct = s.latest.error_pct ?? s.loopLatest?.error_pct ?? null;
    if (ready === 0) return { state: "critical" as BannerState, what: "no app copy is ready" };
    if (errPct !== null && errPct > 5) return { state: "critical" as BannerState, what: `${errPct.toFixed(1)}% of requests are failing` };
    const act = activeDecision(s.decisions, clock);
    if (act) return { state: "acting" as BannerState, what: ACTING[act.d.kind] ?? "The AI is handling something" };
    const lastPass = s.passes[s.passes.length - 1];
    const fails = (lastPass?.agents.failure ?? []).filter((f) => f.startsWith("critical") || f.startsWith("warning"));
    const p95 = valueAt(s.p95.length ? s.p95 : s.p95Loop, clock);
    if (sla !== null && p95 !== null && p95 > sla) return { state: "attention" as BannerState, what: `response time is above target (${Math.round(p95)} ms)` };
    if (fails.length && lastPass && clock - lastPass.t < 120_000) return { state: "attention" as BannerState, what: humanFailure(fails[0]) };
    if (s.lastPass && clock - s.lastPass.t > 120_000)
      return { state: "attention" as BannerState, what: "the AI loop has not checked in recently" };
    if (!s.lastPass && s.source === "live") return { state: "attention" as BannerState, what: "no AI check is recorded yet" };
    return { state: "healthy" as BannerState, what: null };
  }));
}
