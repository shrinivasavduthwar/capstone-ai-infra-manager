import { ChevronDown, FileText } from "lucide-react";
import { useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, LabelList, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from "recharts";
import { useTokens } from "@/charts/EChart";
import { Card, Chip, EmptyState, Segmented } from "@/components/ui";
import results from "@/data/results.json";
import { useStore } from "@/data/store";
import { cn } from "@/lib/utils";

type MKey = "a" | "b" | "c";
interface MethodRes {
  sla_violation_s: number;
  p95_median_ms: number;
  p95_max_ms: number;
  served_rps_mean: number;
  web_worker_hours: number;
  web_worker_usd: number;
  actions: { pod_changes: number; worker_changes: number; pods_max: number; pods_min: number };
  samples: number;
}
interface Run {
  run: string;
  kind: string;
  source: string;
  badge: string;
  scenario: string;
  price_worker_usd_per_hour: number;
  methods: Record<MKey, MethodRes>;
  headline: string;
  best_baseline?: MKey;
  timelines: Partial<Record<MKey, [number, number | null, number | null, number | null][]>>;
  measured_day_minutes: number;
}
const R = results as unknown as { methods: Record<MKey, { name: string; short: string; ours: boolean; detail: string }>; runs: Run[] };
const ORDER: MKey[] = ["a", "b", "c"];

/** "+$0.0066 (+10%)", "−5 changes (−62%)", "+15 s (+50%)", "the same". No % when the baseline is 0. */
export function fmtDelta(diff: number, base: number, unit: string, digits: number): string {
  const r = Number(diff.toFixed(digits));
  if (r === 0) return "the same";
  const sign = r > 0 ? "+" : "−";
  const mag = Math.abs(r).toFixed(digits);
  const val = unit === "$" ? `${sign}$${mag}` : `${sign}${mag} ${unit}`;
  if (base === 0) return val;
  const pct = Math.round((100 * diff) / base);
  return `${val} (${pct > 0 ? "+" : pct < 0 ? "−" : ""}${Math.abs(pct)}%)`;
}

function CompareCard({ title, unit, rows, base, digits = 0, sub }: { title: string; unit: string; rows: { k: MKey; v: number }[]; base: MKey; digits?: number; sub: React.ReactNode }) {
  const tk = useTokens();
  const ours = rows.find((r) => r.k === "c")!.v;
  // every card compares Ours with the same best baseline (least SLA time, ties -> cheaper; scripts/build_results.py)
  const bestBase = rows.find((r) => r.k === base)!;
  const diff = ours - bestBase.v;
  const data = rows.map((r) => ({ name: R.methods[r.k].short, v: r.v, k: r.k }));
  return (
    <Card title={`${title} (${unit})`}>
      <div className="h-44">
        <ResponsiveContainer>
          <BarChart data={data} margin={{ top: 20, right: 8, left: 0, bottom: 0 }}>
            <CartesianGrid vertical={false} stroke={tk.border} strokeDasharray="4 4" />
            <XAxis dataKey="name" tick={{ fill: tk.text2, fontSize: 12 }} axisLine={{ stroke: tk.border }} tickLine={false} />
            <YAxis domain={[0, "auto"]} tick={{ fill: tk.text3, fontSize: 12 }} axisLine={false} tickLine={false} width={44} allowDecimals={digits > 0} />
            <Bar dataKey="v" isAnimationActive={false} radius={[6, 6, 0, 0]} maxBarSize={56}>
              {data.map((d) => (
                <Cell key={d.k} fill={d.k === "c" ? tk.ai : tk.capacity} />
              ))}
              <LabelList dataKey="v" position="top" formatter={(v: number) => v.toFixed(digits)} style={{ fill: tk.text1, fontSize: 12, fontWeight: 600 }} />
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
      <p className="t-cap num mt-2 text-text-2">
        Ours vs {R.methods[bestBase.k].short} (best baseline): {fmtDelta(diff, bestBase.v, unit, digits)}
      </p>
      <div className="t-cap mt-1 text-text-3">{sub}</div>
    </Card>
  );
}

export default function Results() {
  const tk = useTokens();
  const runs = R.runs;
  const scenarios = [...new Set(runs.map((r) => r.scenario))];
  const [scenario, setScenario] = useState(scenarios[0] ?? "");
  const run = runs.find((r) => r.scenario === scenario) ?? null;
  const best = (run?.best_baseline ?? "b") as MKey;
  const [base, setBase] = useState<MKey>(best);
  const [note, setNote] = useState(false);
  const sla = useStore((s) => s.config?.sla_ms ?? null);
  const line = useMemo(() => {
    if (!run) return [];
    const a = run.timelines.c ?? [];
    const b = run.timelines[base] ?? [];
    const n = Math.max(a.length, b.length);
    return Array.from({ length: n }, (_, i) => ({ m: a[i]?.[0] ?? b[i]?.[0], ours: a[i]?.[1] ?? null, base: b[i]?.[1] ?? null }));
  }, [run, base]);
  if (!run) return <EmptyState>No result files with all three methods were found in experiments/results.</EmptyState>;
  const m = run.methods;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start gap-3">
        <p className="t-card min-w-0 flex-1 text-text-1">{run.headline}</p>
        <Chip tone="warn">{run.badge}</Chip>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <label className="t-label flex items-center gap-2 text-text-2">
          Scenario
          <select value={scenario} onChange={(e) => setScenario(e.target.value)} className="t-body h-9 rounded-[8px] border border-border-strong bg-surface px-2 text-text-1">
            {scenarios.map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        </label>
        <span className="t-cap flex items-center gap-1 text-text-2">
          <FileText size={14} strokeWidth={1.5} /> {run.source} · run {run.run}
        </span>
      </div>
      <div className="grid grid-cols-3 gap-4">
        <CompareCard
          base={best}
          title="Reliability: time over target"
          unit="s"
          rows={ORDER.map((k) => ({ k, v: m[k].sla_violation_s }))}
          sub={<span className="num">Response time (p95) median / max: {ORDER.map((k) => `${R.methods[k].short} ${m[k].p95_median_ms} / ${m[k].p95_max_ms} ms`).join(" · ")}. Target {sla ?? "—"} ms; 15-s samples.</span>}
        />
        <CompareCard
          base={best}
          title="Cost: worker machines"
          unit="$"
          digits={4}
          rows={ORDER.map((k) => ({ k, v: m[k].web_worker_usd }))}
          sub={<span className="num">Worker-hours: {ORDER.map((k) => `${R.methods[k].short} ${m[k].web_worker_hours}`).join(" · ")} at ${run.price_worker_usd_per_hour}/h (AWS list price, ap-south-1). The server is the same for all three and not included.</span>}
        />
        <CompareCard
          base={best}
          title="Stability: app-copy changes"
          unit="changes"
          rows={ORDER.map((k) => ({ k, v: m[k].actions.pod_changes }))}
          sub={<span className="num">Machine changes: {ORDER.map((k) => `${R.methods[k].short} ${m[k].actions.worker_changes}`).join(" · ")}. App copies min–max: {ORDER.map((k) => `${R.methods[k].short} ${m[k].actions.pods_min}–${m[k].actions.pods_max}`).join(" · ")}.</span>}
        />
      </div>
      <Card
        title={`Response time during the measured day (ms) — ours vs ${R.methods[base].short}`}
        right={<Segmented<MKey> size="sm" value={base} onChange={setBase} options={(["a", "b"] as MKey[]).map((k) => ({ value: k, label: `vs ${R.methods[k].short}` }))} />}
      >
        <div className="h-56">
          <ResponsiveContainer>
            <LineChart data={line} margin={{ top: 8, right: 64, left: 0, bottom: 0 }}>
              <CartesianGrid vertical={false} stroke={tk.border} strokeDasharray="4 4" />
              <XAxis dataKey="m" type="number" domain={[0, "dataMax"]} tick={{ fill: tk.text3, fontSize: 12 }} axisLine={{ stroke: tk.border }} tickLine={false} unit=" min" />
              <YAxis domain={[0, "auto"]} tick={{ fill: tk.text3, fontSize: 12 }} axisLine={false} tickLine={false} width={44} />
              <RTooltip contentStyle={{ background: tk.surface, border: `1px solid ${tk.border}`, borderRadius: 8, fontSize: 12 }} labelFormatter={(v) => `minute ${Number(v).toFixed(1)}`} formatter={(v: number, n: string) => [`${v} ms`, n === "ours" ? "Ours" : R.methods[base].short]} />
              {sla !== null && <ReferenceLine y={sla} stroke={tk.warn} strokeDasharray="4 4" label={{ value: `target ${sla} ms`, fill: tk.warnText, fontSize: 12, position: "right" }} />}
              <Line type="monotone" dataKey="base" stroke={tk.capacity} strokeWidth={2} dot={false} isAnimationActive={false} connectNulls={false} />
              <Line type="monotone" dataKey="ours" stroke={tk.ai} strokeWidth={2} dot={false} isAnimationActive={false} connectNulls={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>
        <p className="t-cap mt-1 text-text-3">One run per method ({run.badge.toLowerCase()}): each method replayed the same {run.measured_day_minutes}-minute measured day with the same spike, one after another.</p>
      </Card>
      <Card>
        <button onClick={() => setNote(!note)} className="t-card flex w-full items-center justify-between text-text-1">
          How the runs were made fair <ChevronDown size={16} className={cn("transition-transform", note && "rotate-180")} />
        </button>
        {note && (
          <ul className="t-body mt-3 list-disc space-y-1 pl-5 text-text-2">
            <li>Same traffic: Locust replays the same trace for every method from its own start time, with the same injected spike (docs/pilot_protocol.md).</li>
            <li>Same start: a warm-up day at 8 app copies + one worker, then web reset to 3 app copies and the worker removed before each measured day.</li>
            <li>Same machines: server m7i-flex.large, workers c7i-flex.large for every method; the load-generator worker runs only Locust.</li>
            {ORDER.map((k) => (
              <li key={k}>
                <b>{k}) {R.methods[k].name}:</b> {R.methods[k].detail}.
              </li>
            ))}
            <li>Only one repeat so far (pilot). The final runs drop into the same files and this page rebuilds from them.</li>
          </ul>
        )}
      </Card>
    </div>
  );
}
