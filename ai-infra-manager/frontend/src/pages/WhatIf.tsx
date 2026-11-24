import { FlaskConical, Loader2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { EChart, useTokens, type EOption } from "@/charts/EChart";
import { Answer, Card, EmptyState, useDebounced } from "@/components/ui";
import { COPY } from "@/copy/strings";
import { useShallow } from "zustand/react/shallow";
import { useStore, valueAt } from "@/data/store";
import { post } from "@/lib/api";
import { useMotion } from "@/motion/tokens";

interface Setup {
  machines: number;
  workers: number;
  app_copies: number;
  p95_ms: number;
  worker_usd_per_hour: number;
}
interface Res {
  available: boolean;
  why?: string;
  note?: string;
  limits?: { rps: [number, number]; pods: [number, number]; workers: [number, number] };
  current?: Setup;
  needed?: Setup | null;
  max_setup?: Setup;
  needed_why?: string | null;
  curve?: { rps: number[]; current: number[]; needed: number[]; needed_is_max: boolean };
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

function Big({ label, now, next, unit, digits = 0, prefix = "", sub }: { label: string; now: number | undefined; next: number | undefined | null; unit: string; digits?: number; prefix?: string; sub?: string }) {
  const f = (v: number | undefined | null) => (v === undefined || v === null ? "—" : `${prefix}${v.toFixed(digits)}`);
  return (
    <div className="rounded-[12px] border border-border p-4" data-testid={`whatif-${label}`}>
      <div className="t-label text-text-2">{label}</div>
      <div className="mt-1 flex items-baseline gap-2">
        <span className="t-label num text-text-3">{f(now)} →</span>
        <span className="t-hero num text-text-1">{f(next)}</span>
        <span className="t-label text-text-2">{unit}</span>
      </div>
      {sub && <div className="t-cap mt-1 text-text-3">{sub}</div>}
    </div>
  );
}

export default function WhatIf() {
  const tk = useTokens();
  const { reduce } = useMotion();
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

  const maxW = res?.limits?.workers?.[1] ?? 2;
  const need = res?.needed ?? null;
  const c = res?.current;
  const curveLabel = (s: Setup | undefined | null) => (s ? `${s.app_copies} app copies, ${s.workers} worker${s.workers === 1 ? "" : "s"}` : "");
  const neededSetup = need ?? res?.max_setup ?? null;
  const option: EOption = useMemo(() => {
    const cv = res?.curve;
    if (!cv || !res?.sla_ms) return {};
    const sla = res.sla_ms;
    const top = Math.max(...cv.current, ...cv.needed);
    const yMax = Math.max(Math.ceil((sla * 1.3) / 100) * 100, Math.min(Math.ceil(top / 100) * 100, sla * 4));
    const at = res.current ? [rps, res.current.p95_ms] : null;
    const atNeed = need ? [rps, need.p95_ms] : null;
    const same = need && c && need.app_copies === c.app_copies && need.workers === c.workers;
    return {
      grid: { left: 48, right: 24, top: 52, bottom: 40 },
      legend: { top: 0, left: 56, textStyle: { color: tk.text2, fontSize: 12 }, itemWidth: 18 },
      tooltip: { trigger: "axis", backgroundColor: tk.surface, borderColor: tk.border, textStyle: { color: tk.text1, fontSize: 12 },
                 valueFormatter: (v: number) => `${Math.round(v)} ms` },
      xAxis: { type: "value", min: cv.rps[0], max: cv.rps[cv.rps.length - 1], name: "traffic (req/s)", nameLocation: "middle", nameGap: 26,
               nameTextStyle: { color: tk.text3, fontSize: 12 }, axisLabel: { color: tk.text3, fontSize: 12 }, axisLine: { lineStyle: { color: tk.border } }, splitLine: { show: false } },
      yAxis: { type: "value", min: 0, max: yMax, name: "p95 (ms)", nameTextStyle: { color: tk.text3, fontSize: 12, align: "right" },
               axisLabel: { color: tk.text3, fontSize: 12 }, splitLine: { lineStyle: { color: tk.border, type: "dashed" } } },
      series: [
        { name: `Current: ${curveLabel(c)}`, type: "line", data: cv.rps.map((r, i) => [r, cv.current[i]]), showSymbol: false, smooth: 0.2,
          lineStyle: { width: 2, color: tk.system }, itemStyle: { color: tk.system }, clip: true,
          markLine: { silent: true, symbol: "none", data: [
            { yAxis: sla, lineStyle: { color: tk.warn, type: [6, 4], width: 1.5 }, label: { formatter: `target ${sla} ms`, color: tk.warnText, fontSize: 12, position: "insideEndTop" } },
            { xAxis: rps, lineStyle: { color: tk.text3, width: 1 }, label: { formatter: `${rps} req/s`, color: tk.text3, fontSize: 12, position: "end" } },
          ] },
          markPoint: at ? { symbol: "circle", symbolSize: 9, data: [{ coord: at, itemStyle: { color: tk.system } }], label: { show: false } } : undefined },
        ...(same ? [] : [{
          name: `${need ? "Needed" : "Largest setup"}: ${curveLabel(neededSetup)}`, type: "line", data: cv.rps.map((r, i) => [r, cv.needed[i]]), showSymbol: false, smooth: 0.2,
          lineStyle: { width: 2, color: tk.ai, type: [6, 4] }, itemStyle: { color: tk.ai }, clip: true,
          markPoint: atNeed ? { symbol: "circle", symbolSize: 9, data: [{ coord: atNeed, itemStyle: { color: tk.ai } }], label: { show: false } } : undefined,
        }]),
      ],
    };
  }, [res, rps, tk, need, c, neededSetup]); // eslint-disable-line react-hooks/exhaustive-deps

  const offChart = res?.curve && res.sla_ms ? Math.max(...res.curve.current, ...res.curve.needed) > res.sla_ms * 4 : false;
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
              "Needed" is the smallest setup (fewest workers, then fewest app copies) that the twin predicts keeps response time under the target at this traffic, searched over the range twin v1 was fitted and checked on: 10–340 req/s, 1–10 app copies, 0–2 workers. Twin v1 is a steady-state model (no ramp term); it is optimistic during fast ramps.
            </p>
          </div>
        </Card>
        <div className="col-span-8 space-y-4">
          {res && !res.available ? (
            <Card><EmptyState>{res.why}</EmptyState></Card>
          ) : (
            <>
              <div className="grid grid-cols-2 gap-4">
                <Big label="Machines needed (server + workers)" now={c?.machines} next={need?.machines} unit=""
                     sub={need ? `Workers: ${need.workers} of ${maxW} max (now ${c?.workers ?? "—"})` : c ? `Workers now: ${c.workers} of ${maxW} max` : undefined} />
                <Big label="App copies needed" now={c?.app_copies} next={need?.app_copies} unit="" />
                <Big label="Expected response time (p95)" now={c?.p95_ms} next={need?.p95_ms} unit="ms" sub={res?.sla_ms ? `target under ${res.sla_ms} ms` : undefined} />
                <Big label="Worker cost" now={c?.worker_usd_per_hour} next={need?.worker_usd_per_hour} unit="/ hour" digits={3} prefix="$" sub="the server is always on and not included" />
              </div>
              {res?.needed_why && <p className="t-body text-warn" data-testid="whatif-none">{res.needed_why}</p>}
              <Card title="Response time vs traffic (ms)" right={busy ? <Loader2 size={16} className="animate-spin text-text-3" /> : null}>
                <div className="h-64">{res?.curve ? <EChart option={option} className="h-full" reduce={reduce} /> : null}</div>
                <p className="t-cap mt-1 text-text-3">
                  Simulation only — nothing is changed. The twin's steady-state p95 at each traffic level for the current setup
                  {need ? " and the needed one" : res?.needed_why ? " and the largest setup (none meets the target)" : ""}; the dots mark the selected traffic.
                  {offChart ? ` Values above ${res!.sla_ms! * 4} ms are off the chart.` : ""}
                </p>
              </Card>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
