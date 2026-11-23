import { FlaskConical, Loader2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from "recharts";
import { useTokens } from "@/charts/EChart";
import { Answer, Card, EmptyState, useDebounced } from "@/components/ui";
import { COPY } from "@/copy/strings";
import { useShallow } from "zustand/react/shallow";
import { useStore, valueAt } from "@/data/store";
import { post } from "@/lib/api";

interface Res {
  available: boolean;
  why?: string;
  note?: string;
  limits?: { rps: [number, number]; pods: [number, number]; workers: [number, number] };
  current?: { machines: number; app_copies: number; p95_ms: number; worker_usd_per_hour: number };
  needed?: { machines: number; app_copies: number; p95_ms: number; worker_usd_per_hour: number } | null;
  needed_why?: string | null;
  path?: { t_s: number; p95_ms: number; pods: number; workers: number }[];
  sla_ms?: number;
  model?: string;
}

function Slider({ label, value, min, max, step = 1, onChange, unit }: { label: string; value: number; min: number; max: number; step?: number; onChange: (v: number) => void; unit?: string }) {
  return (
    <label className="block">
      <div className="t-label flex justify-between text-text-2">
        <span>{label}</span>
        <span className="num text-text-1">{value}{unit}</span>
      </div>
      <input type="range" min={min} max={max} step={step} value={value} onChange={(e) => onChange(Number(e.target.value))} className="mt-2 w-full accent-[var(--system)]" />
      <div className="t-cap flex justify-between text-text-3"><span>{min}</span><span>{max}</span></div>
    </label>
  );
}

function Big({ label, now, next, unit, digits = 0, prefix = "" }: { label: string; now: number | undefined; next: number | undefined | null; unit: string; digits?: number; prefix?: string }) {
  const f = (v: number | undefined | null) => (v === undefined || v === null ? "—" : `${prefix}${v.toFixed(digits)}`);
  return (
    <div className="rounded-[12px] border border-border p-4">
      <div className="t-label text-text-2">{label}</div>
      <div className="mt-1 flex items-baseline gap-2">
        <span className="t-label num text-text-3">{f(now)} →</span>
        <span className="t-hero num text-text-1">{f(next)}</span>
        <span className="t-label text-text-2">{unit}</span>
      </div>
    </div>
  );
}

export default function WhatIf() {
  const tk = useTokens();
  const cur = useStore(useShallow((s) => ({ rps: valueAt(s.rpsLoop.length ? s.rpsLoop : s.rps, s.clock), ready: s.loopLatest?.spec ?? s.loopLatest?.ready ?? null, workers: s.loopLatest?.workers_ready ?? null })));
  const [rps, setRps] = useState(() => Math.max(10, Math.min(340, Math.round(cur.rps ?? 100))));
  const [pods, setPods] = useState(() => Math.max(1, Math.min(10, cur.ready ?? 4)));
  const [workers, setWorkers] = useState(() => Math.max(0, Math.min(2, cur.workers ?? 0)));
  const [lose, setLose] = useState(false);
  const [res, setRes] = useState<Res | null>(null);
  const [busy, setBusy] = useState(false);
  const input = useDebounced({ rps, pods, workers, lose }, 300);
  useEffect(() => {
    setBusy(true);
    post<Res>("/api/stratus/whatif", { rps: input.rps, pods: input.pods, workers: input.workers, lose_machine: input.lose })
      .then(setRes)
      .catch((e) => setRes({ available: false, why: String(e.message ?? e) }))
      .finally(() => setBusy(false));
  }, [input]);
  const chart = useMemo(() => (res?.path ?? []).map((p) => ({ m: p.t_s / 60, p95: p.p95_ms })), [res]);
  return (
    <div className="space-y-4">
      <Answer>What would happen if traffic changed or a machine was lost? The digital twin estimates it; nothing is changed.</Answer>
      <div className="t-body flex items-center gap-2 rounded-[12px] bg-ai-soft px-4 py-3 text-text-1">
        <FlaskConical size={18} strokeWidth={1.5} className="text-ai" /> {COPY.sim}
      </div>
      <div className="grid grid-cols-12 gap-4">
        <Card className="col-span-4" title="Scenario">
          <div className="space-y-5">
            <Slider label="Traffic" unit=" req/s" value={rps} min={10} max={340} step={5} onChange={setRps} />
            <Slider label="App copies now" value={pods} min={1} max={10} onChange={setPods} />
            <Slider label="Worker machines now" value={workers} min={0} max={2} onChange={setWorkers} />
            <label className="t-label flex items-center gap-2 text-text-2">
              <input type="checkbox" checked={lose} onChange={(e) => setLose(e.target.checked)} /> Lose a worker machine
            </label>
            <p className="t-cap text-text-3">
              Limited to the range twin v1 was fitted and checked on: 10–340 req/s, 1–10 app copies, 0–2 workers. Twin v1 is a steady-state model (no ramp term), so there is no ramp-speed control; it is optimistic during fast ramps.
            </p>
          </div>
        </Card>
        <div className="col-span-8 space-y-4">
          {res && !res.available ? (
            <Card><EmptyState>{res.why}</EmptyState></Card>
          ) : (
            <>
              <div className="grid grid-cols-2 gap-4">
                <Big label="Machines needed" now={res?.current?.machines} next={res?.needed?.machines} unit="" />
                <Big label="App copies needed" now={res?.current?.app_copies} next={res?.needed?.app_copies} unit="" />
                <Big label="Expected response time (p95)" now={res?.current?.p95_ms} next={res?.needed?.p95_ms} unit="ms" />
                <Big label="Worker cost" now={res?.current?.worker_usd_per_hour} next={res?.needed?.worker_usd_per_hour} unit="/ hour" digits={3} prefix="$" />
              </div>
              {res?.needed_why && <p className="t-body text-warn">{res.needed_why}</p>}
              <Card title="Simulated next 30 minutes: response time (ms)" right={busy ? <Loader2 size={16} className="animate-spin text-text-3" /> : null}>
                <div className="h-52">
                  <ResponsiveContainer>
                    <LineChart data={chart} margin={{ top: 8, right: 70, left: 0, bottom: 0 }}>
                      <CartesianGrid vertical={false} stroke={tk.border} strokeDasharray="4 4" />
                      <XAxis dataKey="m" type="number" domain={[0, 30]} unit=" min" tick={{ fill: tk.text3, fontSize: 12 }} axisLine={{ stroke: tk.border }} tickLine={false} />
                      <YAxis domain={[0, "auto"]} tick={{ fill: tk.text3, fontSize: 12 }} axisLine={false} tickLine={false} width={44} />
                      <RTooltip contentStyle={{ background: tk.surface, border: `1px solid ${tk.border}`, borderRadius: 8, fontSize: 12 }} formatter={(v: number) => [`${v} ms`, "expected p95"]} labelFormatter={(v) => `minute ${Number(v).toFixed(1)}`} />
                      {res?.sla_ms && <ReferenceLine y={res.sla_ms} stroke={tk.warn} strokeDasharray="4 4" label={{ value: `target ${res.sla_ms} ms`, fill: tk.warnText, fontSize: 12, position: "right" }} />}
                      <Line type="monotone" dataKey="p95" stroke={tk.ai} strokeWidth={2} dot={false} isAnimationActive={false} />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
                <p className="t-cap mt-1 text-text-3">The twin applies the needed change now (with the measured start-up delays: app copy ~4–7 s, machine ~45 s) and holds the traffic constant.</p>
              </Card>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
