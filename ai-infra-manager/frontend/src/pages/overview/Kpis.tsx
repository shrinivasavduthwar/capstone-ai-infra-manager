import { Activity, ArrowDown, ArrowUp, Box, Timer, Wallet } from "lucide-react";
import type { ReactNode } from "react";
import { useShallow } from "zustand/react/shallow";
import { AnimatedNumber, Tooltip } from "@/components/ui";
import { fmtUsd } from "@/data/format";
import { missing, useStore, valueAt } from "@/data/store";
import { cn } from "@/lib/utils";

function Tile({ icon, label, value, delta, context, dim }: { icon: ReactNode; label: string; value: ReactNode; delta?: ReactNode; context: ReactNode; dim?: boolean }) {
  return (
    <div className={cn("card flex h-[112px] flex-col justify-between px-5 py-4", dim && "opacity-60")}>
      <div className="flex items-center justify-between gap-2">
        <span className="t-label flex items-center gap-1.5 text-text-2">
          {icon}
          {label}
        </span>
        {delta}
      </div>
      <div className="flex items-baseline gap-1.5 text-text-1">{value}</div>
      <div className="t-cap truncate">{context}</div>
    </div>
  );
}

/** Coloured by meaning: up is bad for response time, good for nothing else here (neutral). */
function Delta({ v, unit, upIsBad, digits = 0, label }: { v: number | null; unit: string; upIsBad?: boolean; digits?: number; label: string }) {
  if (v === null || !Number.isFinite(v)) return null;
  const up = v > 0;
  const tone = Math.abs(v) < 10 ** -digits ? "text-text-3 bg-surface-2" : upIsBad === undefined ? "text-text-2 bg-surface-2" : up === upIsBad ? "text-bad bg-bad-soft" : "text-ok bg-ok-soft";
  return (
    <Tooltip content={label}>
      <span className={cn("t-cap num inline-flex items-center gap-0.5 rounded-full px-2 py-0.5", tone)}>
        {up ? <ArrowUp size={12} /> : <ArrowDown size={12} />}
        {Math.abs(v).toFixed(digits)}
        {unit}
      </span>
    </Tooltip>
  );
}

export function KpiRow() {
  const k = useStore(
    useShallow((s) => {
      const t = s.clock;
      const rpsPts = s.rps.length && s.rps[s.rps.length - 1].t >= t - 60_000 ? s.rps : s.rpsLoop;
      const p95Pts = s.p95.length && s.p95[s.p95.length - 1].t >= t - 60_000 ? s.p95 : s.p95Loop;
      const rps = valueAt(rpsPts, t);
      const rps10 = valueAt(rpsPts, t - 600_000);
      const p95 = valueAt(p95Pts, t);
      const p9510 = valueAt(p95Pts, t - 600_000);
      const ready = s.infraKnown ? Object.values(s.pods).filter((p) => p.state === "ready").length : s.loopLatest?.ready ?? s.latest.ready ?? null;
      const machines = s.infraKnown ? Object.values(s.nodes).filter((n) => n.state === "ready").length : s.loopLatest?.machines ?? null;
      const f = s.forecast;
      const cap = valueAt(s.capacity, t);
      return {
        rps, rps10, p95, p9510, ready, machines, sla: s.config?.sla_ms ?? null,
        fcUsable: !!f?.usable, fcTrusted: f?.trusted ?? null, fcPeak: f?.peakConservative ?? f?.peak ?? null, fcH: f?.horizonS ?? null,
        cap, cost: s.cost?.worker_usd_per_hour ?? null, workers: s.cost?.web_workers ?? null, server: s.cost?.server_usd_per_hour ?? s.config?.prices.server_usd_per_hour ?? null,
        label: s.cost?.label ?? s.config?.prices.label ?? null,
        dim: s.source === "live" && (s.lastRealMsg === null || Date.now() - s.lastRealMsg > 90_000),
        prom: s.rps.length > 0,
      };
    }),
  );
  if (k.rps === null) missing("traffic (req/s)");
  if (k.sla === null) missing("config.sla_ms");
  if (k.cost === null) missing("cost.worker_usd_per_hour");
  const pct = k.rps !== null && k.rps10 ? ((k.rps - k.rps10) / k.rps10) * 100 : null;
  let fcText: ReactNode = <span className="text-text-3">No forecast — reacting to live traffic</span>;
  if (k.fcUsable && k.fcPeak !== null && k.fcH) {
    const over = k.cap !== null && k.fcPeak > k.cap;
    fcText =
      k.fcTrusted === false ? (
        <span className="text-warn">Forecast not trusted — reacting to live traffic</span>
      ) : (
        <span className={over ? "text-warn" : "text-ai"}>
          Peak in next {Math.round(k.fcH / 60)} min: ~{Math.round(k.fcPeak)} req/s{over ? " — more than we can handle" : ""}
        </span>
      );
  }
  const good = k.p95 !== null && k.sla !== null && k.p95 <= k.sla;
  return (
    <div className="grid grid-cols-12 gap-4">
      <div className="col-span-3">
        <Tile dim={k.dim} icon={<Activity size={16} strokeWidth={1.5} />} label="Traffic now" value={<><AnimatedNumber value={k.rps} digits={1} className="t-kpi" /><span className="t-label text-text-2">requests/s</span></>} delta={<Delta v={pct} unit="%" label="vs 10 min ago" />} context={fcText} />
      </div>
      <div className="col-span-3">
        <Tile dim={k.dim} icon={<Timer size={16} strokeWidth={1.5} />} label="Response time" value={<><AnimatedNumber value={k.p95} className="t-kpi" /><span className="t-label text-text-2">ms</span></>} delta={<Delta v={k.p95 !== null && k.p9510 !== null ? k.p95 - k.p9510 : null} unit=" ms" upIsBad label="p95 vs 10 min ago" />} context={k.sla === null || k.p95 === null ? <span className="text-text-3">—</span> : <span className={good ? "text-ok" : "text-warn"}>{good ? "Good" : "Slow"} — target under {k.sla} ms</span>} />
      </div>
      <div className="col-span-3">
        <Tile dim={k.dim} icon={<Box size={16} strokeWidth={1.5} />} label="Running" value={<><AnimatedNumber value={k.ready} className="t-kpi" /><span className="t-label text-text-2">app copies</span></>} context={<span className="text-text-2">{k.machines !== null ? `on ${k.machines} ${k.machines === 1 ? "machine" : "machines"}` : "—"}</span>} />
      </div>
      <div className="col-span-3">
        <Tile dim={k.dim} icon={<Wallet size={16} strokeWidth={1.5} />} label="Worker cost" value={<><AnimatedNumber value={k.cost} digits={3} prefix="$" className="t-kpi" /><span className="t-label text-text-2">/ hour</span></>} context={<Tooltip content={`${k.label ?? "estimate at AWS list price"}, ap-south-1. Worker cost is what Results compares. The server (Machine 1) is always on and not included.`}><span className="text-text-2">{k.workers !== null ? `${k.workers} worker${k.workers === 1 ? "" : "s"}` : "—"} · server {fmtUsd(k.server)}/h always on</span></Tooltip>} />
      </div>
    </div>
  );
}
