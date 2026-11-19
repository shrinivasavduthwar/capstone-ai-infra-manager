import type { CSSProperties } from "react";
import { Bar, BarChart, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { fmt, fmtShort, fmtTime, paramText, SLA_MS } from "@/lib/series";
import { useCommand } from "./useCommand";

/* Direction C — "Signal": bold and kinetic. Ink-black canvas, acid yellow for load, hot coral for
   breaches, electric blue for the agent's actions. Unbounded (heavy display) + Space Mono. Huge
   numbers, thick 3px rules, chunky blocks, sticker labels. Motion: bars spring in, a marquee of
   executed actions, a heartbeat on the live dot. */

const T = {
  "--bg": "#0d0d0d",
  "--fg": "#f4f1e8",
  "--muted": "#8c887d",
  "--panel": "#161616",
  "--panel-2": "#202020",
  "--line": "#f4f1e8",
  "--accent": "#e8ff3a",
  "--accent-fg": "#0d0d0d",
  "--good": "#e8ff3a",
  "--warn": "#ff9f43",
  "--bad": "#ff4f4f",
  "--radius": "0px",
} as CSSProperties;
const display = { fontFamily: '"Unbounded", sans-serif' } as CSSProperties;
const mono = { fontFamily: '"Space Mono", monospace' } as CSSProperties;
const ACID = "#e8ff3a";
const CORAL = "#ff4f4f";
const BLUE = "#4d7cff";

function Sticker({ children, color = ACID, rotate = -3 }: { children: string; color?: string; rotate?: number }) {
  return (
    <span style={{ ...display, background: color, transform: `rotate(${rotate}deg)` }} className="inline-block px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-black">
      {children}
    </span>
  );
}

function Block({ label, value, unit, hot }: { label: string; value: string; unit: string; hot?: boolean }) {
  return (
    <div className="border-[3px] border-[var(--fg)] p-4" style={{ background: hot ? CORAL : "transparent", color: hot ? "#0d0d0d" : undefined }}>
      <div style={mono} className="text-[11px] uppercase tracking-[0.2em] opacity-70">
        {label}
      </div>
      <div className="mt-2 flex items-baseline gap-2">
        <span style={display} className="text-[44px] font-black leading-none tracking-tight">
          {value}
        </span>
        <span style={mono} className="text-xs uppercase opacity-70">
          {unit}
        </span>
      </div>
    </div>
  );
}

export default function Signal() {
  const c = useCommand(90);
  const s = c.s;
  const n = c.now;
  const pods = s?.state?.replicas_spec ?? 0;
  const ready = s?.state?.replicas_available ?? 0;
  const workers = s?.state?.workers_ready ?? 0;
  const p95hot = (n?.p95 ?? 0) > SLA_MS;
  const ticker = [...c.markers].reverse();

  return (
    <div style={T} className="min-h-full overflow-hidden bg-[var(--bg)] text-[var(--fg)]">
      <header className="flex flex-wrap items-center gap-4 border-b-[3px] border-[var(--fg)] px-6 py-3">
        <span style={display} className="text-lg font-black tracking-tight">
          SIGNAL<span style={{ color: ACID }}>/</span>IM
        </span>
        <span style={mono} className="flex items-center gap-2 text-xs uppercase">
          <span className="beat inline-block size-2.5 rounded-full" style={{ background: c.source === "live" ? ACID : "#8c887d" }} />
          {c.source} · {c.latest?.mode ?? "—"} · {c.latest?.policy ?? "—"}
        </span>
        <span style={mono} className="ml-auto text-xs uppercase">
          {c.latest ? fmtTime(c.latest.ts) : "—"} utc · pass #{c.latest?.id ?? "—"}
        </span>
      </header>

      <div className="grid gap-0 lg:grid-cols-[1.35fr_1fr]">
        <section className="border-b-[3px] border-[var(--fg)] p-6 lg:border-b-0 lg:border-r-[3px]">
          <div style={mono} className="text-xs uppercase tracking-[0.25em] text-[var(--muted)]">
            requests per second, now
          </div>
          <div className="flex flex-wrap items-end gap-4">
            <span style={{ ...display, color: ACID }} className="text-[clamp(96px,14vw,184px)] font-black leading-[0.85] tracking-[-0.04em]">
              {fmt(n?.rps, 0)}
            </span>
            <div style={mono} className="mb-3 space-y-1 text-xs uppercase">
              <div>5-min avg {fmt(n?.rps5, 0)}</div>
              {c.forecast?.usable ? (
                <div style={{ color: ACID }}>
                  → {fmt(c.forecast.rps_peak, 0)} in {fmt((c.forecast.peak_in_s ?? 0) / 60, 1)} min
                </div>
              ) : (
                <div className="text-[var(--muted)]">no forecast</div>
              )}
            </div>
          </div>
          <div className="mt-6 h-[230px]">
            <ResponsiveContainer>
              <BarChart data={c.series} barCategoryGap={1} margin={{ top: 4, right: 0, bottom: 0, left: -20 }}>
                <XAxis dataKey="t" tickFormatter={(v) => fmtShort(Number(v))} tick={{ fill: "#8c887d", fontSize: 10, fontFamily: "Space Mono" }} axisLine={{ stroke: "#f4f1e8", strokeWidth: 3 }} tickLine={false} minTickGap={40} />
                <YAxis tick={{ fill: "#8c887d", fontSize: 10, fontFamily: "Space Mono" }} axisLine={false} tickLine={false} />
                <Tooltip cursor={{ fill: "rgba(232,255,58,.08)" }} contentStyle={{ background: "#0d0d0d", border: "3px solid #f4f1e8", borderRadius: 0, fontFamily: "Space Mono", fontSize: 11 }} labelFormatter={(v) => fmtTime(Number(v))} />
                {c.markers.map((m, i) => (
                  <ReferenceLine key={i} x={c.series.reduce((a, p) => (Math.abs(p.t - m.t) < Math.abs(a - m.t) ? p.t : a), c.series[0]?.t ?? 0)} stroke={BLUE} strokeWidth={3} />
                ))}
                <Bar dataKey="rps" name="req/s" animationDuration={700} animationEasing="ease-out">
                  {c.series.map((p, i) => (
                    <Cell key={i} fill={p.p95 !== null && p.p95 > SLA_MS ? CORAL : ACID} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
          <div style={mono} className="mt-2 flex flex-wrap gap-4 text-[11px] uppercase text-[var(--muted)]">
            <span>
              <span style={{ color: ACID }}>■</span> within sla
            </span>
            <span>
              <span style={{ color: CORAL }}>■</span> p95 &gt; {SLA_MS} ms
            </span>
            <span>
              <span style={{ color: BLUE }}>▮</span> agent action
            </span>
            <span className="ml-auto">last {c.windowMin} min</span>
          </div>
        </section>

        <section className="grid grid-cols-2 content-start gap-0">
          <Block label="p95" value={fmt(n?.p95, 0)} unit="ms" hot={p95hot} />
          <Block label="sla breach" value={String(c.slaS)} unit={`s / ${c.windowMin}m`} hot={c.slaS > 0} />
          <div className="col-span-2 border-[3px] border-t-0 border-[var(--fg)] p-4">
            <div style={mono} className="flex justify-between text-[11px] uppercase tracking-[0.2em] opacity-70">
              <span>pods {ready}/{pods}</span>
              <span>web workers {workers}</span>
            </div>
            <div className="mt-3 flex flex-wrap gap-2">
              {Array.from({ length: Math.max(pods, ready) }, (_, i) => (
                <span key={i} className="pop size-10 border-[3px] border-[var(--fg)]" style={{ background: i < ready ? ACID : "transparent", animationDelay: `${i * 60}ms` }} />
              ))}
              {Array.from({ length: workers }, (_, i) => (
                <span key={`w${i}`} style={{ ...display, background: BLUE }} className="pop grid h-10 place-items-center px-3 text-xs font-bold text-black">
                  +WORKER
                </span>
              ))}
            </div>
          </div>
          <Block label="cost" value={fmt(s?.cost?.usd_per_hour, 3)} unit="$/h" />
          <Block label="decide" value={fmt(c.decideMed, 0)} unit="ms median" />
          <div className="col-span-2 border-[3px] border-t-0 border-[var(--fg)] p-4">
            <div className="flex flex-wrap items-center gap-2">
              <span style={mono} className="text-[11px] uppercase tracking-[0.2em] opacity-70">
                decision
              </span>
              {c.latest?.summary?.scaling?.proactive && <Sticker>proactive</Sticker>}
              {c.latest?.summary?.action?.status && <Sticker color={c.latest.summary.action.status === "success" ? BLUE : "#f4f1e8"} rotate={2}>{c.latest.summary.action.status}</Sticker>}
            </div>
            <div style={display} className="mt-2 text-3xl font-black uppercase leading-none">
              {c.decisionAction.replace("_", " ")}
            </div>
            <div style={mono} className="mt-1 text-sm" >
              {paramText(c.decisionParams)}
            </div>
            <ul style={mono} className="mt-3 space-y-1.5 text-[11px] leading-snug text-[#d8d4c8]">
              {c.reasons.slice(0, 4).map((r, i) => (
                <li key={i}>→ {r}</li>
              ))}
            </ul>
          </div>
        </section>
      </div>

      <div className="overflow-hidden border-t-[3px] border-[var(--fg)] py-2" style={{ background: ACID }}>
        <div className="marquee flex w-max gap-10 whitespace-nowrap text-black" style={display}>
          {(ticker.length ? [...ticker, ...ticker] : []).map((m, i) => (
            <span key={i} className="text-sm font-bold uppercase">
              {fmtShort(m.t)} · {m.label} {m.proactive ? "· forecast" : ""} · {m.status}
            </span>
          ))}
          {!ticker.length && <span className="px-6 text-sm font-bold uppercase">no actions in the last {c.windowMin} minutes</span>}
        </div>
      </div>
      <style>{`
        @keyframes sg-beat { 0%,100% { transform: scale(1) } 15% { transform: scale(1.5) } 30% { transform: scale(1) } }
        .beat { animation: sg-beat 1.4s ease-in-out infinite }
        @keyframes sg-pop { from { transform: scale(.4); opacity: 0 } to { transform: none; opacity: 1 } }
        .pop { animation: sg-pop .35s cubic-bezier(.3,1.6,.5,1) both }
        @keyframes sg-marquee { from { transform: translateX(0) } to { transform: translateX(-50%) } }
        .marquee { animation: sg-marquee 40s linear infinite }
        @media (prefers-reduced-motion: reduce) { .beat, .pop, .marquee { animation: none } }
      `}</style>
    </div>
  );
}
