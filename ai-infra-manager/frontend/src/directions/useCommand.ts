import { useMemo } from "react";
import { useData } from "@/lib/data";
import { executed, slaSeconds, toSeries, type Point } from "@/lib/series";
import type { ActionRow, Pass } from "@/lib/types";

export interface Marker {
  t: number;
  label: string;
  kind: "up" | "down" | "node+" | "node-" | "recovery" | "other";
  proactive: boolean;
  status: string;
  by: string;
}

function markerFor(a: ActionRow, passes: Pass[]): Marker {
  const p = a.params ?? {};
  let label = a.action;
  let kind: Marker["kind"] = "other";
  if (a.action === "scale_pods") {
    const before = Number((a.before as Record<string, unknown>)?.replicas_spec ?? NaN);
    const to = Number(p.replicas);
    kind = Number.isFinite(before) && to < before ? "down" : "up";
    label = `pods → ${to}`;
  } else if (a.action === "scale_nodes") {
    kind = Number(p.delta) > 0 ? "node+" : "node-";
    label = Number(p.delta) > 0 ? "+1 worker" : "−1 worker";
  } else if (["rollback", "restart_pod", "replace_node", "block_ip"].includes(a.action)) {
    kind = "recovery";
  }
  const pass = a.decision_id ? passes.find((x) => x.decision_id === a.decision_id) : undefined;
  return {
    t: new Date(a.ts).getTime(),
    label,
    kind,
    proactive: !!pass?.summary?.scaling?.proactive,
    status: a.status,
    by: a.requested_by,
  };
}

/** Everything a Command Center needs, derived from recorded passes/actions only. */
export function useCommand(windowMin = 90) {
  const d = useData();
  return useMemo(() => {
    const all = d.passes;
    const latest = d.latest;
    const tEnd = latest ? new Date(latest.ts).getTime() : Date.now();
    const passes = all.filter((p) => new Date(p.ts).getTime() >= tEnd - windowMin * 60_000);
    const series: Point[] = toSeries(passes);
    const acts = executed(d.actions).filter((a) => new Date(a.ts).getTime() >= tEnd - windowMin * 60_000);
    const markers = acts.map((a) => markerFor(a, passes));
    const s = latest?.summary;
    const f = s?.monitoring?.forecast;
    const now = series[series.length - 1];
    const scaleUps = passes.filter((p) => p.summary?.scaling?.kind === "scale_up" && p.summary?.action?.status === "success");
    const proactiveUps = scaleUps.filter((p) => p.summary?.scaling?.proactive);
    const decideMs = series.map((x) => x.decideMs).filter((x): x is number => x !== null);
    const passMs = series.map((x) => x.passMs).filter((x): x is number => x !== null);
    const med = (xs: number[]) => (xs.length ? [...xs].sort((a, b) => a - b)[Math.floor(xs.length / 2)] : null);
    const forecastPath =
      f?.usable && f.rps && latest
        ? f.rps.map((v, i) => ({ t: new Date(f.made_at ?? latest.ts).getTime() + (i + 1) * 15_000, fc: v }))
        : [];
    return {
      source: d.source,
      ws: d.ws,
      latest,
      s,
      now,
      series,
      markers,
      forecast: f,
      forecastPath,
      slaS: slaSeconds(series),
      windowMin,
      scaleUps: scaleUps.length,
      proactiveUps: proactiveUps.length,
      decideMed: med(decideMs),
      passMed: med(passMs),
      timings: s?.timings ?? {},
      reasons: s?.decision?.reasons ?? [],
      decisionAction: s?.decision?.action ?? "—",
      decisionParams: s?.decision?.params ?? {},
      recentDecisions: [...passes]
        .reverse()
        .filter((p) => (p.summary?.decision?.action ?? "wait") !== "wait")
        .slice(0, 8),
      plannedRps: Number(s?.scaling?.policy_detail?.planned_rps ?? NaN),
    };
  }, [d.passes, d.actions, d.latest, d.source, d.ws, windowMin]);
}

export const PIPELINE = ["collect", "monitoring", "failure", "cost", "security", "recovery", "decision", "execute", "verify"] as const;
