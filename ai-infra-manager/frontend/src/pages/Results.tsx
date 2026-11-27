import { ChevronDown, FileText } from "lucide-react";
import { useMemo, useState } from "react";
import { Bar, CartesianGrid, Cell, ComposedChart, ErrorBar, Line, LineChart, ReferenceLine, ResponsiveContainer, Scatter, Tooltip as RTooltip, XAxis, YAxis } from "recharts";
import { useTokens } from "@/charts/EChart";
import { Card, Chip, EmptyState, Segmented } from "@/components/ui";
import results from "@/data/results.json";
import { useStore } from "@/data/store";
import { cn } from "@/lib/utils";

type Win = "D" | "D_tail";
type Metric = "sla_violation_s" | "p95_median_ms" | "p95_max_ms" | "web_worker_usd" | "web_worker_hours" | "pod_changes" | "worker_changes";
interface Stat { n: number; mean: number; sd: number; ci95: [number, number]; values: Record<string, number> }
interface FinalWin { per_method: Record<"a" | "b" | "c", Record<Metric, Stat>>; paired: Record<"a-b" | "c-b", Record<Metric, Stat>>; headline: string }
interface Final { run: string; source: string; badge: string; repeats: number; excluded: Record<string, unknown>; order: string[]; price_worker_usd_per_hour: number; windows: Record<Win, FinalWin> }
interface Older { run: string; source: string; badge: string; scenario: string; methods: string[]; price_worker_usd_per_hour: number; windows: Partial<Record<Win, { per_method: Record<string, Record<Metric, number>>; headline: string }>>; timelines: Record<string, [number, number | null][]> }
interface MethodInfo { name: string; short: string; ours: boolean; detail: string }
const R = results as unknown as { methods: Record<string, MethodInfo>; windows: Record<Win, string>; final: Final | null; older: Older[] };

const METRICS: { k: Metric; title: string; unit: string; digits: number }[] = [
  { k: "sla_violation_s", title: "Time over target (SLA)", unit: "s", digits: 0 },
  { k: "web_worker_usd", title: "Worker cost", unit: "$", digits: 4 },
  { k: "web_worker_hours", title: "Worker-hours", unit: "h", digits: 3 },
  { k: "pod_changes", title: "Pod changes", unit: "changes", digits: 1 },
  { k: "worker_changes", title: "Node changes", unit: "changes", digits: 1 },
  { k: "p95_median_ms", title: "p95 median", unit: "ms", digits: 1 },
  { k: "p95_max_ms", title: "p95 max", unit: "ms", digits: 1 },
];
const REPEATS = ["r1", "r2", "r3"];
const FINAL_ORDER = ["a", "b", "c"] as const;
const TICK: Record<string, string> = { a: "Threshold", b: "HPA", c: "Ours" };

function fmt(v: number | null | undefined, unit: string, digits: number): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const s = Math.abs(v).toFixed(digits);
  const sign = v < 0 ? "−" : "";
  return unit === "$" ? `${sign}$${s}` : `${sign}${s}${unit === "changes" ? "" : ` ${unit}`}`;
}

/** Signed difference: "+$0.0066", "−5.3", "0" (exactly equal). */
export function fmtDiff(v: number, unit: string, digits: number): string {
  const r = Number(v.toFixed(digits));
  if (r === 0) return "0";
  return (r > 0 ? "+" : "") + fmt(r, unit, digits).replace(/^(?=\d|\$)/, "");
}

/** Bar = mean over the 3 repeats, error bar = ± 1 sd, dots = the repeats r1 / r2 / r3. */
function MeanCard({ title, unit, digits, win, metric }: { title: string; unit: string; digits: number; win: FinalWin; metric: Metric }) {
  const tk = useTokens();
  const data = FINAL_ORDER.map((k) => {
    const s = win.per_method[k][metric];
    return { name: TICK[k], k, mean: s.mean, err: s.sd, ...Object.fromEntries(REPEATS.map((r) => [r, s.values[r]])) };
  });
  const dots = data.flatMap((d) => REPEATS.map((r, i) => ({ name: d.name, v: (d as unknown as Record<string, number>)[r], r, i })));
  const c = win.per_method.c[metric];
  const b = win.per_method.b[metric];
  const diff = win.paired["c-b"][metric];
  return (
    <Card title={`${title} (${unit === "changes" ? "count" : unit})`}>
      <div className="h-44">
        <ResponsiveContainer>
          <ComposedChart data={data} margin={{ top: 10, right: 8, left: 0, bottom: 0 }}>
            <CartesianGrid vertical={false} stroke={tk.border} strokeDasharray="4 4" />
            <XAxis dataKey="name" type="category" interval={0} allowDuplicatedCategory={false} tick={{ fill: tk.text2, fontSize: 12 }} axisLine={{ stroke: tk.border }} tickLine={false} />
            <YAxis domain={[0, "auto"]} tick={{ fill: tk.text3, fontSize: 12 }} axisLine={false} tickLine={false} width={48} allowDecimals={digits > 0} />
            <RTooltip
              contentStyle={{ background: tk.surface, border: `1px solid ${tk.border}`, borderRadius: 8, fontSize: 12 }}
              formatter={(v: number, n: string) => [fmt(v, unit, digits), n === "mean" ? "mean of 3" : n === "v" ? "one repeat" : n]}
            />
            <Bar dataKey="mean" isAnimationActive={false} radius={[6, 6, 0, 0]} maxBarSize={56} fillOpacity={0.85}>
              {data.map((d) => (
                <Cell key={d.k} fill={d.k === "c" ? tk.ai : tk.capacity} />
              ))}
              <ErrorBar dataKey="err" width={10} strokeWidth={1.5} stroke={tk.text1} direction="y" />
            </Bar>
            <Scatter data={dots} dataKey="v" fill={tk.text1} isAnimationActive={false} shape={(p: { cx?: number; cy?: number; payload?: { i: number } }) => <circle cx={(p.cx ?? 0) + ((p.payload?.i ?? 1) - 1) * 9} cy={p.cy} r={3.5} fill={tk.surface} stroke={tk.text1} strokeWidth={1.5} />} />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <p className="t-cap num mt-2 text-text-2">
        <b className="text-text-1">Ours {fmt(c.mean, unit, digits)} ± {fmt(c.sd, unit, digits)}</b> · HPA {fmt(b.mean, unit, digits)} ± {fmt(b.sd, unit, digits)} · Threshold {fmt(win.per_method.a[metric].mean, unit, digits)} ± {fmt(win.per_method.a[metric].sd, unit, digits)}
      </p>
      <p className="t-cap num mt-1 text-text-3">
        Ours − HPA per repeat: {REPEATS.map((r) => `${r} ${fmtDiff(diff.values[r], unit, digits)}`).join(" · ")}
      </p>
    </Card>
  );
}

function PairedTable({ win }: { win: FinalWin }) {
  return (
    <Card title="Paired differences vs HPA + ASG (same repeat = same traffic block)">
      <div className="overflow-x-auto">
        <table className="t-body num w-full text-left">
          <thead className="t-label text-text-2">
            <tr>
              <th className="py-2 pr-4 font-medium">Metric</th>
              <th className="py-2 pr-4 font-medium">Ours − HPA + ASG: mean ± sd</th>
              <th className="py-2 pr-4 font-medium">r1 · r2 · r3</th>
              <th className="py-2 pr-4 font-medium">Threshold − HPA + ASG: mean ± sd</th>
              <th className="py-2 font-medium">r1 · r2 · r3</th>
            </tr>
          </thead>
          <tbody>
            {METRICS.map((m) => (
              <tr key={m.k} className="border-t border-border">
                <td className="py-2 pr-4 text-text-1">
                  {m.title} ({m.unit})
                </td>
                {(["c-b", "a-b"] as const).map((p) => {
                  const s = win.paired[p][m.k];
                  return [
                    <td key={p + "m"} className={cn("py-2 pr-4", p === "c-b" ? "font-semibold text-text-1" : "text-text-2")}>
                      {fmtDiff(s.mean, m.unit, m.digits)} ± {fmt(s.sd, m.unit, m.digits)}
                    </td>,
                    <td key={p + "v"} className="py-2 pr-4 text-text-3">
                      {REPEATS.map((r) => fmtDiff(s.values[r], m.unit, m.digits)).join(" · ")}
                    </td>,
                  ];
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="t-cap mt-2 text-text-3">Negative = lower than HPA + ASG. 3 repeats each; the repeats are the pairing unit (each replays its own block of the reserved days).</p>
    </Card>
  );
}

function FinalView({ f, win, setWin }: { f: Final; win: Win; setWin: (w: Win) => void }) {
  const w = f.windows[win];
  return (
    <>
      <div className="flex flex-wrap items-start gap-3">
        <p className="t-card min-w-0 flex-1 text-text-1">{w.headline}</p>
        <Chip tone="ok">{f.badge}</Chip>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <Segmented<Win> value={win} onChange={setWin} options={(["D", "D_tail"] as Win[]).map((k) => ({ value: k, label: k === "D" ? "Measured day (D)" : "D + 20-min tail" }))} />
        <span className="t-cap flex items-center gap-1 text-text-2">
          <FileText size={14} strokeWidth={1.5} /> {f.source} · run order {f.order.join(", ")}
          {Object.keys(f.excluded).length === 0 ? " · no run excluded" : ` · excluded: ${Object.keys(f.excluded).join(", ")}`}
        </span>
      </div>
      <div className="grid grid-cols-3 gap-4">
        {METRICS.slice(0, 3).map((m) => (
          <MeanCard key={m.k} {...m} win={w} metric={m.k} />
        ))}
      </div>
      <div className="grid grid-cols-4 gap-4">
        {METRICS.slice(3).map((m) => (
          <MeanCard key={m.k} {...m} win={w} metric={m.k} />
        ))}
      </div>
      <PairedTable win={w} />
      <p className="t-cap text-text-3">
        Bars: mean of 3 repeats; whiskers: ± 1 standard deviation; dots: the three repeats (r1, r2, r3, left to right). Worker cost = worker-hours × ${f.price_worker_usd_per_hour}/h (AWS list price,
        ap-south-1); the server is the same for every method and not included. 15-s samples; target p95 300 ms.
      </p>
    </>
  );
}

function OlderView({ o, win, setWin }: { o: Older; win: Win; setWin: (w: Win) => void }) {
  const tk = useTokens();
  const sla = useStore((s) => s.config?.sla_ms ?? null);
  const avail = (["D", "D_tail"] as Win[]).filter((k) => o.windows[k]);
  const w = o.windows[win] ?? o.windows[avail[0]]!;
  const ours = o.methods.find((k) => R.methods[k].ours && (k === "c" || k === "c1b")) ?? o.methods[o.methods.length - 1];
  const line = useMemo(() => {
    const a = o.timelines[ours] ?? [];
    const b = o.timelines.b ?? [];
    const n = Math.max(a.length, b.length);
    return Array.from({ length: n }, (_, i) => ({ m: a[i]?.[0] ?? b[i]?.[0], ours: a[i]?.[1] ?? null, base: b[i]?.[1] ?? null }));
  }, [o, ours]);
  return (
    <>
      <div className="flex flex-wrap items-start gap-3">
        <p className="t-card min-w-0 flex-1 text-text-1">{w.headline}</p>
        <Chip tone="warn">{o.badge}</Chip>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        {avail.length > 1 && <Segmented<Win> value={win} onChange={setWin} options={avail.map((k) => ({ value: k, label: k === "D" ? "Measured day (D)" : "D + 20-min tail" }))} />}
        <span className="t-cap flex items-center gap-1 text-text-2">
          <FileText size={14} strokeWidth={1.5} /> {o.source} · {o.scenario}
        </span>
      </div>
      <Card title="One run per method (older run, not the final result)">
        <div className="overflow-x-auto">
          <table className="t-body num w-full text-left">
            <thead className="t-label text-text-2">
              <tr>
                <th className="py-2 pr-4 font-medium">Metric</th>
                {o.methods.map((k) => (
                  <th key={k} className="py-2 pr-4 font-medium">
                    {R.methods[k].short}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {METRICS.map((m) => (
                <tr key={m.k} className="border-t border-border">
                  <td className="py-2 pr-4 text-text-1">
                    {m.title} ({m.unit})
                  </td>
                  {o.methods.map((k) => (
                    <td key={k} className={cn("py-2 pr-4", R.methods[k].ours ? "text-text-1" : "text-text-2")}>
                      {fmt(w.per_method[k][m.k], m.unit, m.k === "pod_changes" || m.k === "worker_changes" ? 0 : m.digits)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
      <Card title={`Response time during the measured day (ms) — ${R.methods[ours].short} vs HPA + ASG`}>
        <div className="h-56">
          <ResponsiveContainer>
            <LineChart data={line} margin={{ top: 8, right: 64, left: 0, bottom: 0 }}>
              <CartesianGrid vertical={false} stroke={tk.border} strokeDasharray="4 4" />
              <XAxis dataKey="m" type="number" domain={[0, "dataMax"]} tick={{ fill: tk.text3, fontSize: 12 }} axisLine={{ stroke: tk.border }} tickLine={false} unit=" min" />
              <YAxis domain={[0, "auto"]} tick={{ fill: tk.text3, fontSize: 12 }} axisLine={false} tickLine={false} width={44} />
              <RTooltip contentStyle={{ background: tk.surface, border: `1px solid ${tk.border}`, borderRadius: 8, fontSize: 12 }} labelFormatter={(v) => `minute ${Number(v).toFixed(1)}`} formatter={(v: number, n: string) => [`${v} ms`, n === "ours" ? R.methods[ours].short : "HPA + ASG"]} />
              {sla !== null && <ReferenceLine y={sla} stroke={tk.warn} strokeDasharray="4 4" label={{ value: `target ${sla} ms`, fill: tk.warnText, fontSize: 12, position: "right" }} />}
              <Line type="monotone" dataKey="base" stroke={tk.capacity} strokeWidth={2} dot={false} isAnimationActive={false} connectNulls={false} />
              <Line type="monotone" dataKey="ours" stroke={tk.ai} strokeWidth={2} dot={false} isAnimationActive={false} connectNulls={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      </Card>
    </>
  );
}

export default function Results() {
  const options = [...(R.final ? [{ value: "final", label: "Final runs (3 repeats)" }] : []), ...R.older.map((o) => ({ value: o.run, label: `${o.badge} · ${o.run}` }))];
  // deep links: /results?show=val1&win=D (defaults: the final runs, D + tail)
  const q = new URLSearchParams(location.search);
  const [sel, setSel] = useState(options.some((o) => o.value === q.get("show")) ? q.get("show")! : (options[0]?.value ?? ""));
  const [win, setWin] = useState<Win>(q.get("win") === "D" ? "D" : "D_tail");
  const [note, setNote] = useState(false);
  const older = R.older.find((o) => o.run === sel) ?? null;
  if (!options.length) return <EmptyState>No result files were found in experiments/results.</EmptyState>;
  return (
    <div className="space-y-4">
      <label className="t-label flex items-center gap-2 text-text-2">
        Results
        <select value={sel} onChange={(e) => setSel(e.target.value)} className="t-body h-9 rounded-[8px] border border-border-strong bg-surface px-2 text-text-1">
          {options.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      </label>
      {sel === "final" && R.final ? <FinalView f={R.final} win={win} setWin={setWin} /> : older ? <OlderView o={older} win={win} setWin={setWin} /> : null}
      <Card>
        <button onClick={() => setNote(!note)} className="t-card flex w-full items-center justify-between text-text-1">
          How the runs were made fair <ChevronDown size={16} className={cn("transition-transform", note && "rotate-180")} />
        </button>
        {note && (
          <ul className="t-body mt-3 list-disc space-y-1 pl-5 text-text-2">
            <li>Same traffic: Locust replays recorded Wikipedia days (compressed to 60 min) with a flash sale; the final runs used reserved days that were never used for training, tuning or tests.</li>
            <li>3 repeats per method in a fixed, balanced order (r1 a, b, c · r2 c, b, a · r3 b, c, a); each repeat replays its own 3-day block.</li>
            <li>Same start: web reset to 3 app copies and the web worker removed before every measured day (checked at each start).</li>
            <li>Same machines: server m7i-flex.large, workers c7i-flex.large for every method; the load-generator worker runs only Locust.</li>
            <li>Ours was frozen before the final runs (candidate c1b on image c369348), chosen on the validation run by a fixed rule.</li>
            {FINAL_ORDER.map((k) => (
              <li key={k}>
                <b>{k}) {R.methods[k].name}:</b> {R.methods[k].detail}.
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}
