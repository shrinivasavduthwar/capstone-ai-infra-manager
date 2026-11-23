import { Loader2, Play, Sparkles } from "lucide-react";
import { useMemo, useState } from "react";
import { useNavigate, useLocation } from "react-router-dom";
import { EChart, rgba, useTokens, type EOption } from "@/charts/EChart";
import { dateShort, hhmm, hhmmss } from "@/data/format";
import { replay, seek } from "@/data/sources";
import { useStore } from "@/data/store";
import { post } from "@/lib/api";
import { useTracker, Tracker } from "@/pages/overview/DecisionPanel";
import { Button, Chip, Drawer, Gloss, OutcomeChip } from "./ui";

function Block({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="border-t border-border pt-3">
      <h3 className="t-label mb-1 text-text-2">{title}</h3>
      <div className="t-body text-text-1">{children}</div>
    </section>
  );
}

export function DecisionDrawer({ id, onClose }: { id: number | null; onClose: () => void }) {
  const x = useStore((s) => (id === null ? null : s.decisions.find((d) => d.d.id === id) ?? null));
  const rps = useStore((s) => (s.rps.length ? s.rps : s.rpsLoop));
  const source = useStore((s) => s.source);
  const tk = useTokens();
  const steps = useTracker(x);
  const nav = useNavigate();
  const loc = useLocation();
  const [more, setMore] = useState<{ answer: string; source: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const mini: EOption | null = useMemo(() => {
    if (!x) return null;
    const pts = rps.filter((p) => p.t >= x.t - 600_000 && p.t <= x.t + 60_000).map((p) => [p.t, p.v]);
    if (!pts.length) return null;
    return {
      animation: false,
      grid: { left: 36, right: 8, top: 8, bottom: 22 },
      xAxis: { type: "time", axisLabel: { color: tk.text3, fontSize: 12, formatter: (v: number) => hhmm(v) }, axisLine: { lineStyle: { color: tk.border } }, splitLine: { show: false } },
      yAxis: { type: "value", min: 0, splitNumber: 3, axisLabel: { color: tk.text3, fontSize: 12 }, splitLine: { lineStyle: { color: tk.border, type: "dashed" } } },
      series: [
        { type: "line", data: pts, showSymbol: false, smooth: 0.3, smoothMonotone: "x", lineStyle: { color: tk.system, width: 2 }, areaStyle: { color: rgba(tk.system, 0.1) }, markLine: { symbol: "none", silent: true, data: [{ xAxis: x.t, lineStyle: { color: tk.ai }, label: { formatter: "decision", color: tk.ai, fontSize: 12 } }] } },
      ],
    };
  }, [x, rps, tk]);
  if (!x) return <Drawer open={id !== null} onOpenChange={(o) => !o && onClose()} title="Decision">{null}</Drawer>;
  const d = x.d;
  const inRun = source === "replay" && replay.events.length && x.t >= replay.t0 && x.t <= replay.t1;
  return (
    <Drawer open={id !== null} onOpenChange={(o) => !o && onClose()} title={<span className="flex items-center gap-2"><Sparkles size={16} strokeWidth={1.5} className="text-ai" />Decision #{d.id}</span>}>
      <div className="space-y-4">
        <div className="t-cap flex flex-wrap items-center gap-1.5 text-text-3">
          <span>{dateShort(x.t)} {hhmmss(x.t)} UTC</span>
          <Chip tone="ai" title={d.decided_by.detail}>Decided by: {d.decided_by.label}</Chip>
          <OutcomeChip o={x.verified?.outcome ?? (x.executing ? { state: "checking", label: "Checking…", text: null } : null)} mode={d.mode} />
        </div>
        <p className="t-card text-text-1">{d.sentence}</p>
        <Tracker steps={steps} />
        <Block title="What it saw">
          {d.saw.text ?? "—"}
          {d.saw.failures.length > 0 && <div className="t-cap mt-1 text-warn">Failures: {d.saw.failures.join("; ")}</div>}
          {mini && <EChart option={mini} className="mt-2 h-28" drawOnce={false} />}
        </Block>
        <Block title="What it predicted">
          {d.predicted.text}
          {d.predicted.capacity_rps !== null && <div className="t-cap mt-1 text-text-2">What the machines could handle then: {Math.round(d.predicted.capacity_rps)} req/s (measured model).</div>}
          {d.predicted.twin && <div className="t-cap mono mt-1 text-text-3">{d.predicted.twin}</div>}
        </Block>
        <Block title="What it did">
          {d.did.text}
          <div className="t-cap mt-1 text-text-2">{d.did.execution}</div>
          <div className="t-cap mono mt-1 text-text-3"><Gloss tech={d.action.startsWith("scale_pods") ? "pods" : d.action.startsWith("scale_nodes") ? "nodes" : d.action}>{d.did.technical}</Gloss></div>
        </Block>
        <Block title="What it expected">{d.expected.text ?? "—"}</Block>
        <Block title="What happened">
          {x.verified?.outcome.text ?? (x.executing ? "Checking… (judged 3 minutes after the action)" : "Not executed, so there is nothing to judge.")}
          {x.verified?.outcome.before_ms !== undefined && x.verified?.outcome.after_ms !== undefined && (
            <div className="t-cap num mt-1 text-text-2">
              Response time before {x.verified.outcome.before_ms ?? "—"} ms → after {x.verified.outcome.after_ms} ms (max {x.verified.outcome.max_ms} ms in the 1–3 min window)
            </div>
          )}
        </Block>
        <Block title="Recorded reasons (technical)">
          <ul className="t-cap mono list-disc space-y-1 pl-4 text-text-2">
            {d.reasons.map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ul>
        </Block>
        <div className="flex flex-wrap gap-2 border-t border-border pt-3">
          {inRun && (
            <Button variant="outline" onClick={() => { seek(x.t - 30_000); onClose(); nav("/" + loc.search); }}>
              <Play size={14} /> Replay this moment
            </Button>
          )}
          <Button variant="ghost" disabled={busy} onClick={async () => {
            setBusy(true);
            try { setMore(await post(`/api/stratus/decisions/${d.id}/explain`, {})); } catch (e) { setMore({ answer: `Couldn't explain more — ${(e as Error).message}. Nothing was changed.`, source: "error" }); }
            setBusy(false);
          }}>
            {busy ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} />} Explain more
          </Button>
        </div>
        {more && (
          <div className="rounded-[12px] bg-ai-soft p-3">
            <p className="t-body text-text-1">{more.answer}</p>
            <p className="t-cap mt-1 text-text-2">Written by the language model ({more.source}) from the recorded decision; numbers are checked against the record. The sentence above is the template and is authoritative.</p>
          </div>
        )}
      </div>
    </Drawer>
  );
}
