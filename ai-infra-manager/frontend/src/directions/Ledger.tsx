import type { CSSProperties, ReactNode } from "react";
import { Area, AreaChart, ComposedChart, Line, LineChart, ReferenceDot, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { fmt, fmtShort, fmtTime, paramText, SLA_MS, type Point } from "@/lib/series";
import { PIPELINE, useCommand } from "./useCommand";

/* Direction B — "Ledger": a calm editorial analytics page. Warm paper, ink-black type, one
   vermilion accent for what changed, Fraunces for headline numbers, Source Serif for prose,
   Inter for labels. Charts are thin ink lines with direct annotations instead of legends and
   grids. Motion: annotations and numbers fade in softly. */

const T = {
  "--bg": "#f6f2ea",
  "--fg": "#1d1b18",
  "--muted": "#7a7268",
  "--panel": "#fbf8f2",
  "--panel-2": "#efe9de",
  "--line": "#ddd4c5",
  "--accent": "#d6452b",
  "--accent-fg": "#ffffff",
  "--good": "#3b7a57",
  "--warn": "#b8811d",
  "--bad": "#b3261e",
  "--radius": "0px",
  "--font-sans": '"Inter", sans-serif',
  "--font-mono": '"IBM Plex Mono", monospace',
} as CSSProperties;

const serif = { fontFamily: '"Fraunces", serif' } as CSSProperties;
const prose = { fontFamily: '"Source Serif 4", serif' } as CSSProperties;
const INK = "#1d1b18";
const VERM = "#d6452b";
const tick = { fill: "#7a7268", fontSize: 11, fontFamily: "Inter" };

function Kicker({ children }: { children: ReactNode }) {
  return <div className="text-[11px] font-semibold uppercase tracking-[0.16em] text-[var(--muted)]">{children}</div>;
}

function Figure({ label, value, unit, data, k, note }: { label: string; value: string; unit: string; data: Point[]; k: keyof Point; note?: string }) {
  return (
    <div className="fade-in border-t border-[var(--fg)] pt-3">
      <Kicker>{label}</Kicker>
      <div className="mt-1 flex items-baseline gap-1.5">
        <span style={serif} className="text-[44px] font-light leading-none tracking-tight">
          {value}
        </span>
        <span className="text-sm text-[var(--muted)]">{unit}</span>
      </div>
      <div className="mt-2 h-9">
        <ResponsiveContainer>
          <LineChart data={data}>
            <Line dataKey={k as string} stroke={INK} strokeWidth={1} dot={false} isAnimationActive={false} type="monotone" />
          </LineChart>
        </ResponsiveContainer>
      </div>
      {note && <p className="mt-1 text-xs text-[var(--muted)]">{note}</p>}
    </div>
  );
}

export default function Ledger() {
  const c = useCommand(90);
  const s = c.s;
  const n = c.now;
  const pods = s?.state?.replicas_spec;
  const workers = s?.state?.workers_ready ?? 0;
  const ups = c.markers.filter((m) => m.kind === "up" || m.kind === "node+");
  const fcData = [...c.series.map((p) => ({ ...p, fc: null as number | null })), ...c.forecastPath.map((f) => ({ t: f.t, fc: f.fc }))];
  const peak = c.series.reduce<Point | null>((a, p) => (p.rps !== null && (!a || (a.rps ?? 0) < p.rps) ? p : a), null);

  return (
    <div style={T} className="min-h-full bg-[var(--bg)] font-[family-name:var(--font-sans)] text-[var(--fg)]">
      <div className="mx-auto max-w-[1180px] px-6 py-8 md:px-10">
        <header className="flex flex-wrap items-end justify-between gap-4 border-b-2 border-[var(--fg)] pb-3">
          <div>
            <Kicker>Infrastructure report · {c.source === "live" ? "live" : "replay"} · {c.latest?.policy ?? "—"} · {c.latest?.mode ?? "—"}</Kicker>
            <h1 style={serif} className="mt-1 text-[34px] font-medium leading-tight tracking-tight">
              Command Center
            </h1>
          </div>
          <div className="text-right text-sm text-[var(--muted)]">
            <div className="tnum">{c.latest ? `${fmtTime(c.latest.ts)} UTC` : "—"}</div>
            <div>pass {c.latest?.id ?? "—"} · stream {c.ws}</div>
          </div>
        </header>

        <p style={prose} className="fade-in mt-6 max-w-[62ch] text-[22px] leading-snug">
          The service is handling <b className="tnum">{fmt(n?.rps, 0)} requests a second</b> at a p95 of{" "}
          <b className="tnum">{fmt(n?.p95, 0)} ms</b> on <b>{pods ?? "—"} pods</b> and{" "}
          <b>
            {workers} web worker{workers === 1 ? "" : "s"}
          </b>
          , costing <b className="tnum">${fmt(s?.cost?.usd_per_hour, 3)}</b> an hour. In the last {c.windowMin} minutes the latency target
          was missed for <b style={{ color: c.slaS ? VERM : undefined }}>{c.slaS} seconds</b>, and{" "}
          {c.proactiveUps > 0 ? (
            <>
              <b style={{ color: VERM }}>{c.proactiveUps}</b> of {c.scaleUps} scale-ups came from the forecast, before demand arrived.
            </>
          ) : (
            <>{c.scaleUps} scale-ups were made, none ahead of demand.</>
          )}
        </p>

        <div className="mt-8 grid grid-cols-2 gap-x-8 gap-y-6 lg:grid-cols-4">
          <Figure label="Demand" value={fmt(n?.rps, 0)} unit="req/s" data={c.series} k="rps" note={`5-minute average ${fmt(n?.rps5, 0)}`} />
          <Figure label="p95 latency" value={fmt(n?.p95, 0)} unit="ms" data={c.series} k="p95" note={`target ${SLA_MS} ms`} />
          <Figure label="Pods" value={`${s?.state?.replicas_available ?? "—"}`} unit={`of ${pods ?? "—"} ready`} data={c.series} k="pods" note={`${workers} web worker${workers === 1 ? "" : "s"} ready`} />
          <Figure label="Cost" value={fmt(s?.cost?.usd_per_hour, 3)} unit="$/h" data={c.series} k="usd" note="instances + IPv4 + volumes" />
        </div>

        <section className="mt-12 grid gap-10 lg:grid-cols-[1fr_330px]">
          <div>
            <Kicker>Figure 1</Kicker>
            <h2 style={serif} className="mt-1 text-2xl font-medium">
              Demand, the forecast, and every change the agent made
            </h2>
            <div className="mt-4 h-[330px]">
              <ResponsiveContainer>
                <ComposedChart data={fcData} margin={{ top: 24, right: 16, bottom: 4, left: -12 }}>
                  <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} tickFormatter={fmtShort} tick={tick} axisLine={{ stroke: INK }} tickLine={false} />
                  <YAxis tick={tick} axisLine={false} tickLine={false} width={44} />
                  <Tooltip contentStyle={{ background: "#fbf8f2", border: "1px solid #ddd4c5", borderRadius: 0, fontFamily: "Inter", fontSize: 12 }} labelFormatter={(v) => fmtTime(Number(v))} />
                  <Line dataKey="rps" name="req/s" stroke={INK} strokeWidth={1.4} dot={false} isAnimationActive={false} type="monotone" />
                  <Line dataKey="fc" name="forecast" stroke={VERM} strokeWidth={1.4} strokeDasharray="1 3" strokeLinecap="round" dot={false} isAnimationActive={false} />
                  {c.markers.map((m, i) => (
                    <ReferenceLine
                      key={i}
                      x={m.t}
                      stroke={m.proactive ? VERM : "#b9ae9c"}
                      strokeWidth={m.proactive ? 1.2 : 0.8}
                      label={{ value: m.label, position: "top", fill: m.proactive ? VERM : "#7a7268", fontSize: 11, fontFamily: "Inter" }}
                    />
                  ))}
                  {peak && peak.rps !== null && (
                    <ReferenceDot x={peak.t} y={peak.rps} r={3} fill={INK} stroke="none" label={{ value: `peak ${peak.rps.toFixed(0)}`, position: "right", fontSize: 11, fill: INK, fontFamily: "Inter" }} />
                  )}
                </ComposedChart>
              </ResponsiveContainer>
            </div>
            <p className="mt-2 text-xs text-[var(--muted)]">
              Black: measured requests per second. Dotted red: the {c.forecast?.model ?? "forecast"} for the next 10 minutes. Vertical rules: actions
              executed; red ones were proactive (forecast-driven).
            </p>

            <div className="mt-10 grid gap-8 md:grid-cols-2">
              <div>
                <Kicker>Figure 2 · Latency against the target</Kicker>
                <div className="mt-3 h-[140px]">
                  <ResponsiveContainer>
                    <AreaChart data={c.series} margin={{ top: 4, right: 4, bottom: 0, left: -12 }}>
                      <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} tickFormatter={fmtShort} tick={tick} axisLine={{ stroke: INK }} tickLine={false} />
                      <YAxis tick={tick} axisLine={false} tickLine={false} width={44} />
                      <ReferenceLine y={SLA_MS} stroke={VERM} strokeDasharray="4 3" label={{ value: "300 ms", position: "insideTopRight", fill: VERM, fontSize: 10 }} />
                      <Area dataKey="p95" stroke={INK} strokeWidth={1} fill="#e6dccb" isAnimationActive={false} type="monotone" />
                    </AreaChart>
                  </ResponsiveContainer>
                </div>
              </div>
              <div>
                <Kicker>Figure 3 · Where one pass spends its time</Kicker>
                <ul className="mt-3 space-y-1.5 text-sm">
                  {PIPELINE.map((k) => {
                    const v = c.timings[k] ?? 0;
                    const max = Math.max(...PIPELINE.map((x) => c.timings[x] ?? 0), 1);
                    return (
                      <li key={k} className="grid grid-cols-[86px_1fr_64px] items-center gap-2">
                        <span className="text-[var(--muted)]">{k}</span>
                        <span className="h-[3px] bg-[var(--line)]">
                          <span className="block h-full bg-[var(--fg)]" style={{ width: `${Math.max(1, (v / max) * 100)}%` }} />
                        </span>
                        <span className="tnum text-right">{v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${v.toFixed(1)} ms`}</span>
                      </li>
                    );
                  })}
                </ul>
                <p className="mt-2 text-xs text-[var(--muted)]">Median decision {fmt(c.decideMed, 1)} ms; reading Prometheus, Kubernetes and AWS dominates the pass.</p>
              </div>
            </div>
          </div>

          <aside className="border-l border-[var(--line)] pl-8">
            <Kicker>The latest decision</Kicker>
            <div style={serif} className="mt-1 text-[28px] font-medium leading-tight">
              {c.decisionAction.replace("_", " ")}
            </div>
            <div className="mono text-xs text-[var(--muted)]">{paramText(c.decisionParams)}</div>
            <div style={prose} className="mt-4 space-y-3 text-[15px] leading-relaxed">
              {c.reasons.slice(0, 5).map((r, i) => (
                <p key={i} className={i === 0 ? "first-letter:float-left first-letter:mr-1 first-letter:text-[42px] first-letter:leading-[0.8]" : ""}>
                  {r}
                </p>
              ))}
            </div>
            <div className="mt-8">
              <Kicker>Changes in this window</Kicker>
              <ol className="mt-2 space-y-2 text-sm">
                {ups.length + c.markers.length === 0 && <li className="text-[var(--muted)]">None.</li>}
                {[...c.markers].reverse().slice(0, 8).map((m, i) => (
                  <li key={i} className="flex gap-3 border-b border-[var(--line)] pb-2">
                    <span className="tnum text-[var(--muted)]">{fmtShort(m.t)}</span>
                    <span style={{ color: m.proactive ? VERM : undefined }}>{m.label}</span>
                    <span className="ml-auto text-xs text-[var(--muted)]">{m.proactive ? "forecast" : m.by}</span>
                  </li>
                ))}
              </ol>
            </div>
          </aside>
        </section>
      </div>
      <style>{`
        @keyframes ld-fade { from { opacity: 0; transform: translateY(4px) } to { opacity: 1; transform: none } }
        .fade-in { animation: ld-fade .6s ease-out both }
      `}</style>
    </div>
  );
}
