import type { CSSProperties, ReactNode } from "react";
import {
  Area,
  ComposedChart,
  Line,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { fmt, fmtShort, fmtTime, paramText, SLA_MS } from "@/lib/series";
import { PIPELINE, useCommand } from "./useCommand";

/* Direction A — "Flight Deck": a dark mission-control console. Phosphor green on blue-black,
   amber for forecasts and warnings, IBM Plex Mono/Condensed, square corners, dense grid,
   segmented meters, a terminal-style decision log. Motion: the live dot, a scan sweep on each new
   pass, meters easing to new values. */

const T = {
  "--bg": "#070b0d",
  "--fg": "#d3f5e3",
  "--muted": "#5f7d73",
  "--panel": "#0b1214",
  "--panel-2": "#101b1e",
  "--line": "#16282a",
  "--accent": "#5cf2a6",
  "--accent-fg": "#04140c",
  "--good": "#5cf2a6",
  "--warn": "#ffb547",
  "--bad": "#ff5c5c",
  "--radius": "2px",
  "--font-sans": '"IBM Plex Sans Condensed", sans-serif',
  "--font-mono": '"IBM Plex Mono", monospace',
} as CSSProperties;

function Panel({ title, right, children, className = "" }: { title: string; right?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`relative border border-[var(--line)] bg-[var(--panel)] ${className}`}>
      <header className="flex items-center justify-between border-b border-[var(--line)] px-3 py-1.5">
        <h2 className="mono text-[10px] font-medium uppercase tracking-[0.22em] text-[var(--muted)]">
          <span className="text-[var(--accent)]">▍</span>
          {title}
        </h2>
        <div className="mono text-[10px] text-[var(--muted)]">{right}</div>
      </header>
      {children}
    </section>
  );
}

function Meter({ value, max, warnAt, badAt, segments = 24 }: { value: number | null; max: number; warnAt?: number; badAt?: number; segments?: number }) {
  const lit = value === null ? 0 : Math.round(Math.min(1, value / max) * segments);
  return (
    <div className="mt-2 flex gap-[2px]">
      {Array.from({ length: segments }, (_, i) => {
        const v = ((i + 1) / segments) * max;
        const c = badAt !== undefined && v > badAt ? "var(--bad)" : warnAt !== undefined && v > warnAt ? "var(--warn)" : "var(--accent)";
        return (
          <span
            key={i}
            className="h-2 flex-1 transition-[background,opacity] duration-500"
            style={{ background: i < lit ? c : "var(--line)", opacity: i < lit ? 1 : 0.6 }}
          />
        );
      })}
    </div>
  );
}

function Readout({ label, value, unit, sub, children }: { label: string; value: ReactNode; unit?: string; sub?: ReactNode; children?: ReactNode }) {
  return (
    <div className="border border-[var(--line)] bg-[var(--panel)] px-3 py-2.5">
      <div className="mono text-[10px] uppercase tracking-[0.22em] text-[var(--muted)]">{label}</div>
      <div className="mono mt-1 flex items-baseline gap-1.5">
        <span className="text-[28px] font-semibold leading-none tracking-tight text-[var(--fg)]">{value}</span>
        {unit && <span className="text-[11px] text-[var(--muted)]">{unit}</span>}
      </div>
      {children}
      {sub && <div className="mono mt-1.5 text-[10px] text-[var(--muted)]">{sub}</div>}
    </div>
  );
}

const tip = {
  contentStyle: { background: "#0b1214", border: "1px solid #16282a", borderRadius: 2, fontFamily: "IBM Plex Mono", fontSize: 11 },
  labelStyle: { color: "#5f7d73" },
};

export default function FlightDeck() {
  const c = useCommand(90);
  const s = c.s;
  const p95 = c.now?.p95 ?? null;
  const pods = s?.state?.replicas_spec ?? null;
  const podsReady = s?.state?.replicas_available ?? null;
  const workers = s?.state?.workers_ready ?? 0;
  const joining = s?.state?.workers_joining ?? 0;
  const totalMs = PIPELINE.reduce((a, k) => a + (c.timings[k] ?? 0), 0);
  const fcData = [...c.series.map((p) => ({ ...p, fc: null as number | null })), ...c.forecastPath.map((f) => ({ t: f.t, fc: f.fc }))];

  return (
    <div style={T} className="min-h-full bg-[var(--bg)] font-[family-name:var(--font-sans)] text-[var(--fg)]">
      <div
        className="pointer-events-none fixed inset-0 opacity-[0.05]"
        style={{ backgroundImage: "linear-gradient(#5cf2a6 1px, transparent 1px), linear-gradient(90deg, #5cf2a6 1px, transparent 1px)", backgroundSize: "32px 32px" }}
      />
      {/* top strip */}
      <div className="mono relative flex flex-wrap items-center gap-x-5 gap-y-1 border-b border-[var(--line)] bg-[#050809] px-4 py-2 text-[11px] uppercase tracking-[0.18em]">
        <span className="font-semibold text-[var(--accent)]">IM//OPS</span>
        <span className="flex items-center gap-1.5">
          <span className="live-dot inline-block size-1.5 rounded-full" style={{ background: c.source === "live" ? "var(--accent)" : "var(--warn)" }} />
          {c.source === "live" ? `live · stream ${c.ws}` : "replay"}
        </span>
        <span className="text-[var(--muted)]">mode</span>
        <span>{c.latest?.mode ?? "—"}</span>
        <span className="text-[var(--muted)]">policy</span>
        <span>{c.latest?.policy ?? "—"}</span>
        <span className="text-[var(--muted)]">pass</span>
        <span>#{c.latest?.id ?? "—"}</span>
        <span className="ml-auto text-[var(--fg)]">{c.latest ? fmtTime(c.latest.ts) : "--:--:--"} UTC</span>
      </div>

      <div className="relative grid gap-2 p-2 lg:grid-cols-[1fr_340px]">
        <div className="space-y-2">
          <div className="grid grid-cols-2 gap-2 xl:grid-cols-5">
            <Readout label="demand" value={fmt(c.now?.rps, 0)} unit="req/s" sub={`5-min avg ${fmt(c.now?.rps5, 0)}`}>
              <Meter value={c.now?.rps ?? null} max={330} warnAt={226} />
            </Readout>
            <Readout label="p95 latency" value={fmt(p95, 0)} unit="ms" sub={`SLA ${SLA_MS} ms`}>
              <Meter value={p95} max={600} warnAt={200} badAt={SLA_MS} />
            </Readout>
            <Readout label="web pods" value={`${podsReady ?? "—"}/${pods ?? "—"}`} unit="ready" sub="guardrail 1–10">
              <Meter value={podsReady} max={10} segments={10} />
            </Readout>
            <Readout label="web workers" value={workers} unit={joining ? `+${joining} joining` : "ready"} sub={`ASG desired ${s?.state?.asg_desired ?? "—"} (incl. load gen)`}>
              <Meter value={workers + joining} max={2} segments={2} />
            </Readout>
            <Readout label="cost now" value={fmt(s?.cost?.usd_per_hour, 3)} unit="$/h" sub={`SLA breach ${c.slaS} s / ${c.windowMin} min`}>
              <Meter value={c.slaS} max={600} warnAt={1} badAt={120} />
            </Readout>
          </div>

          <Panel title="demand · forecast · actions" right={`${c.windowMin} min window`}>
            <div key={c.latest?.id} className="relative h-[290px] overflow-hidden px-1 pt-2">
              <div className="scan pointer-events-none absolute inset-y-0 w-24" />
              <ResponsiveContainer>
                <ComposedChart data={fcData} margin={{ top: 8, right: 12, bottom: 0, left: -8 }}>
                  <defs>
                    <linearGradient id="fd-area" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor="#5cf2a6" stopOpacity={0.35} />
                      <stop offset="100%" stopColor="#5cf2a6" stopOpacity={0} />
                    </linearGradient>
                  </defs>
                  <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} tickFormatter={fmtShort} stroke="#2c4a46" tick={{ fill: "#5f7d73", fontSize: 10, fontFamily: "IBM Plex Mono" }} tickLine={false} />
                  <YAxis stroke="#2c4a46" tick={{ fill: "#5f7d73", fontSize: 10, fontFamily: "IBM Plex Mono" }} tickLine={false} axisLine={false} width={40} />
                  <Tooltip {...tip} labelFormatter={(v) => fmtTime(Number(v))} />
                  <ReferenceLine y={226} stroke="#ffb547" strokeDasharray="2 4" label={{ value: "server saturates 226", fill: "#ffb547", fontSize: 9, position: "insideTopLeft", fontFamily: "IBM Plex Mono" }} />
                  <Area dataKey="rps" name="req/s" type="stepAfter" stroke="#5cf2a6" strokeWidth={1.5} fill="url(#fd-area)" isAnimationActive={false} connectNulls={false} />
                  <Line dataKey="fc" name="forecast" stroke="#ffb547" strokeDasharray="5 3" strokeWidth={1.5} dot={false} isAnimationActive={false} />
                  {c.markers.map((m, i) => (
                    <ReferenceLine
                      key={i}
                      x={m.t}
                      stroke={m.kind === "down" || m.kind === "node-" ? "#5f7d73" : m.proactive ? "#ffb547" : "#5cf2a6"}
                      strokeDasharray={m.proactive ? "0" : "3 3"}
                      label={{ value: `${m.proactive ? "◆ " : ""}${m.label}`, angle: -90, position: "insideTopRight", fill: "#9fc7b6", fontSize: 9, fontFamily: "IBM Plex Mono" }}
                    />
                  ))}
                </ComposedChart>
              </ResponsiveContainer>
            </div>
          </Panel>

          <div className="grid gap-2 xl:grid-cols-[1fr_1fr]">
            <Panel title="p95 latency vs sla" right={`${c.slaS} s above`}>
              <div className="h-[150px] px-1 pt-2">
                <ResponsiveContainer>
                  <ComposedChart data={c.series} margin={{ top: 4, right: 12, bottom: 0, left: -8 }}>
                    <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} tickFormatter={fmtShort} stroke="#2c4a46" tick={{ fill: "#5f7d73", fontSize: 10 }} tickLine={false} />
                    <YAxis yAxisId="l" stroke="#2c4a46" tick={{ fill: "#5f7d73", fontSize: 10 }} tickLine={false} axisLine={false} width={40} domain={[0, (max: number) => Math.max(400, max)]} />
                    <YAxis yAxisId="r" orientation="right" stroke="#2c4a46" tick={{ fill: "#5f7d73", fontSize: 10 }} tickLine={false} axisLine={false} width={24} domain={[0, 10]} />
                    <Tooltip {...tip} labelFormatter={(v) => fmtTime(Number(v))} />
                    <ReferenceArea yAxisId="l" y1={SLA_MS} y2={100000} fill="#ff5c5c" fillOpacity={0.08} ifOverflow="hidden" />
                    <ReferenceLine yAxisId="l" y={SLA_MS} stroke="#ff5c5c" strokeDasharray="2 3" />
                    <Line yAxisId="r" dataKey="pods" name="pods" type="stepAfter" stroke="#3d6f63" strokeWidth={1} dot={false} isAnimationActive={false} />
                    <Line yAxisId="l" dataKey="p95" name="p95 ms" stroke="#d3f5e3" strokeWidth={1.2} dot={false} isAnimationActive={false} />
                  </ComposedChart>
                </ResponsiveContainer>
              </div>
            </Panel>
            <Panel title="fleet" right={`server + ${workers} web worker${workers === 1 ? "" : "s"}`}>
              <div className="flex h-[150px] items-end gap-3 px-4 pb-4 pt-3">
                {[{ name: "server", kind: "server" }, ...Array.from({ length: workers }, (_, i) => ({ name: `worker ${i + 1}`, kind: "worker" })), ...Array.from({ length: joining }, (_, i) => ({ name: `joining ${i + 1}`, kind: "joining" }))].map((n) => (
                  <div key={n.name} className="flex flex-1 flex-col items-center gap-1.5">
                    <div
                      className="w-full border"
                      style={{
                        height: n.kind === "server" ? 96 : 80,
                        borderColor: n.kind === "joining" ? "#ffb547" : "#2c4a46",
                        borderStyle: n.kind === "joining" ? "dashed" : "solid",
                        background: n.kind === "joining" ? "transparent" : "repeating-linear-gradient(0deg, #0f1d1f 0 7px, #0b1214 7px 9px)",
                      }}
                    />
                    <span className="mono text-[10px] uppercase tracking-widest text-[var(--muted)]">{n.name}</span>
                  </div>
                ))}
                <div className="flex flex-[1.4] flex-col gap-1.5">
                  <div className="grid grid-cols-5 gap-1">
                    {Array.from({ length: 10 }, (_, i) => (
                      <span
                        key={i}
                        className="aspect-square border transition-colors duration-500"
                        style={{
                          borderColor: i < (pods ?? 0) ? "#5cf2a6" : "#16282a",
                          background: i < (podsReady ?? 0) ? "#5cf2a6" : "transparent",
                        }}
                      />
                    ))}
                  </div>
                  <span className="mono text-[10px] uppercase tracking-widest text-[var(--muted)]">pods ■ ready □ starting</span>
                </div>
              </div>
            </Panel>
          </div>

          <Panel title="agent pipeline · last pass" right={`decision median ${fmt(c.decideMed, 1)} ms · pass median ${fmt(c.passMed ? c.passMed / 1000 : null, 1)} s`}>
            <div className="flex h-12 items-stretch gap-[2px] p-2">
              {PIPELINE.map((k) => {
                const v = c.timings[k] ?? 0;
                const w = totalMs ? Math.max(4, (v / totalMs) * 100) : 100 / PIPELINE.length;
                return (
                  <div key={k} className="relative flex min-w-0 flex-col justify-center overflow-hidden border border-[var(--line)] bg-[var(--panel-2)] px-1.5" style={{ flexGrow: w, flexBasis: 0 }} title={`${k} ${v.toFixed(1)} ms`}>
                    <span className="mono truncate text-[9px] uppercase tracking-widest text-[var(--muted)]">{k}</span>
                    <span className="mono truncate text-[11px]">{v >= 1000 ? `${(v / 1000).toFixed(1)}s` : `${v.toFixed(v < 10 ? 1 : 0)}ms`}</span>
                  </div>
                );
              })}
            </div>
          </Panel>
        </div>

        <div className="space-y-2">
          <Panel title="decision" right={c.latest?.summary?.scaling?.proactive ? <span className="text-[var(--warn)]">◆ proactive</span> : "now"}>
            <div className="p-3">
              <div className="mono text-lg font-semibold uppercase tracking-wider text-[var(--accent)]">
                {c.decisionAction} <span className="text-sm font-normal text-[var(--fg)]">{paramText(c.decisionParams)}</span>
              </div>
              <ol className="mt-2 space-y-1.5">
                {c.reasons.map((r, i) => (
                  <li key={i} className="mono border-l border-[var(--line)] pl-2 text-[10.5px] leading-snug text-[#9fc7b6]">
                    {r}
                  </li>
                ))}
              </ol>
            </div>
          </Panel>
          <Panel title="decision log" right={`${c.scaleUps} scale-ups · ${c.proactiveUps} proactive`}>
            <ul className="mono divide-y divide-[var(--line)] text-[11px]">
              {c.recentDecisions.length === 0 && <li className="px-3 py-3 text-[var(--muted)]">all waits in this window</li>}
              {c.recentDecisions.map((p) => {
                const d = p.summary?.decision;
                const st = p.summary?.action?.status ?? "—";
                return (
                  <li key={p.id} className="flex items-center gap-2 px-3 py-1.5">
                    <span className="text-[var(--muted)]">{fmtTime(p.ts)}</span>
                    <span className="truncate">
                      {d?.action} {paramText(d?.params)}
                    </span>
                    {p.summary?.scaling?.proactive && <span className="text-[var(--warn)]">◆</span>}
                    <span className="ml-auto" style={{ color: st === "success" ? "#5cf2a6" : st === "recommended" ? "#ffb547" : "#5f7d73" }}>
                      {st}
                    </span>
                  </li>
                );
              })}
            </ul>
          </Panel>
          <Panel title="forecast" right={c.forecast?.model ?? ""}>
            <div className="mono p-3 text-[11px] leading-relaxed">
              {c.forecast?.usable ? (
                <>
                  <div>
                    peak <span className="text-[var(--warn)]">{fmt(c.forecast.rps_peak, 0)} req/s</span> in {fmt((c.forecast.peak_in_s ?? 0) / 60, 1)} min
                  </div>
                  <div className="text-[var(--muted)]">conservative {fmt(c.forecast.demand_peak_conservative, 0)} (val MAE {fmt(c.forecast.val_mae_at_peak, 1)})</div>
                </>
              ) : (
                <div className="text-[var(--muted)]">{c.forecast?.why ?? "no forecast"}</div>
              )}
            </div>
          </Panel>
        </div>
      </div>
      <style>{`
        @keyframes fd-scan { from { left: -6rem } to { left: 100% } }
        .scan { background: linear-gradient(90deg, transparent, rgba(92,242,166,.10), transparent); animation: fd-scan 1.2s ease-out 1; }
        @media (prefers-reduced-motion: reduce) { .scan { display: none } }
      `}</style>
    </div>
  );
}
