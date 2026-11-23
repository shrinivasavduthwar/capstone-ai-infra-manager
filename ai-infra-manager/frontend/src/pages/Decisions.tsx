import { Ban, Box, RotateCcw, Server, ShieldCheck, Sparkles, Wrench } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { DecisionDrawer } from "@/components/DecisionDrawer";
import { Answer, Card, Chip, EmptyState, OutcomeChip, Skeleton } from "@/components/ui";
import { COPY } from "@/copy/strings";
import { dateShort, hhmmss } from "@/data/format";
import { useStore } from "@/data/store";
import type { Decision, Ev } from "@/data/types";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

const FILTERS = [
  { id: "all", label: "All" },
  { id: "add", label: "Added capacity" },
  { id: "remove", label: "Removed capacity" },
  { id: "fix", label: "Fixed a problem" },
  { id: "block", label: "Blocked an attack" },
  { id: "rollback", label: "Rolled back" },
] as const;
type F = (typeof FILTERS)[number]["id"];
const match = (f: F, k: string) =>
  f === "all" ||
  (f === "add" && (k === "pods_up" || k === "node_up")) ||
  (f === "remove" && (k === "pods_down" || k === "node_down")) ||
  (f === "fix" && (k === "restart_pod" || k === "replace_node" || k === "rollback")) ||
  (f === "block" && k === "block_ip") ||
  (f === "rollback" && k === "rollback");

function KindIcon({ k }: { k: string }) {
  const p = { size: 16, strokeWidth: 1.5 };
  if (k.startsWith("pods")) return <Box {...p} />;
  if (k.startsWith("node") || k === "replace_node") return <Server {...p} />;
  if (k === "rollback") return <RotateCcw {...p} />;
  if (k === "block_ip") return <ShieldCheck {...p} />;
  if (k === "restart_pod") return <Wrench {...p} />;
  return <Sparkles {...p} />;
}

interface ApiView {
  items: Decision[];
  summary: { checks: number; acted: number; recommended: number; worked: number; partly: number; didnt: number; checking: number; not_judged: number; note: string | null };
}

export default function Decisions() {
  const source = useStore((s) => s.source);
  const all = useStore((s) => s.decisions);
  const passes = useStore((s) => s.passes);
  const clock = useStore((s) => s.clock);
  const [filter, setFilter] = useState<F>("all");
  const [waits, setWaits] = useState(false);
  const [open, setOpen] = useState<number | null>(null);
  const [live, setLive] = useState<ApiView | null>(null);
  const [err, setErr] = useState<string | null>(null);

  // live: the server-side view of the decision log (the same template), folded into the store for the drawer
  useEffect(() => {
    if (source !== "live") return;
    api<ApiView>(`/api/stratus/decisions?limit=300&include_waits=${waits}`)
      .then((v) => {
        setLive(v);
        const evs: Ev[] = [];
        for (const d of v.items) {
          if (d.action === "wait") continue;
          evs.push({ type: "decision.created", ts: d.ts, serverTs: d.ts, data: d as unknown as Record<string, unknown> });
          const a = d.actions?.find((x) => x.id === d.action_id);
          if (a && ["success", "rolled_back", "pending"].includes(a.status))
            evs.push({ type: "decision.executing", ts: a.ts, serverTs: a.ts, data: { decisionId: d.id, actionId: a.id, status: a.status, message: a.message } });
          if (d.result && d.result.state !== "not_executed" && d.result.state !== "checking")
            evs.push({ type: "decision.verified", ts: d.ts, serverTs: d.ts, data: { decisionId: d.id, outcome: d.result } });
        }
        useStore.getState().ingestMany(evs.sort((a, b) => a.ts.localeCompare(b.ts)));
      })
      .catch((e) => setErr(String(e.message ?? e)));
  }, [source, waits]);

  const rows = useMemo(() => {
    const ds = all.filter((x) => x.t <= clock && match(filter, x.d.kind)).slice().reverse();
    return ds;
  }, [all, clock, filter]);
  const waitRows = useMemo(
    () => (waits ? passes.filter((p) => p.t <= clock && (p.decision.action ?? "wait") === "wait").slice(-200).reverse() : []),
    [waits, passes, clock],
  );

  const sum = useMemo(() => {
    if (source === "live" && live) return live.summary;
    const visible = all.filter((x) => x.t <= clock);
    const acted = visible.filter((x) => x.executing);
    const st = acted.map((x) => x.verified?.outcome.state ?? "checking");
    return {
      checks: passes.filter((p) => p.t <= clock).length,
      acted: acted.length,
      recommended: visible.filter((x) => x.d.status === "recommended").length,
      worked: st.filter((s) => s === "worked").length,
      partly: st.filter((s) => s === "partly").length,
      didnt: st.filter((s) => s === "didnt").length,
      checking: st.filter((s) => s === "checking").length,
      not_judged: st.filter((s) => s === "not_judged").length,
      note: null,
    };
  }, [source, live, all, passes, clock]);

  const loading = source === "live" && !live && !err;
  return (
    <div className="space-y-4">
      <Answer>Every choice the AI made, who decided it, and whether it worked.</Answer>
      <div className="flex flex-wrap items-center gap-2">
        {FILTERS.map((f) => (
          <button key={f.id} onClick={() => setFilter(f.id)} className={cn("t-label rounded-full border px-3 py-1", filter === f.id ? "border-system bg-system-soft text-system" : "border-border bg-surface text-text-2 hover:bg-surface-2")}>
            {f.label}
          </button>
        ))}
        <label className="t-label ml-auto flex items-center gap-2 text-text-2">
          <input type="checkbox" checked={waits} onChange={(e) => setWaits(e.target.checked)} /> Show checks with no change
        </label>
      </div>
      <p className="t-body num text-text-2">
        Checked {sum.checks} times · acted {sum.acted} times · {sum.worked} worked · {sum.partly} partly · {sum.didnt} didn't
        {sum.checking ? ` · ${sum.checking} checking` : ""}
        {sum.not_judged ? ` · ${sum.not_judged} not judged` : ""}
        {sum.recommended ? ` · ${sum.recommended} recommended only (not executed)` : ""}
        {sum.note ? ` (${sum.note})` : ""}
      </p>
      <Card>
        {loading && <Skeleton className="h-64" />}
        {err && <EmptyState>Couldn't load decisions — {err}.</EmptyState>}
        {!loading && !err && rows.length === 0 && waitRows.length === 0 && <EmptyState>{COPY.empty.noDecisions}</EmptyState>}
        {(rows.length > 0 || waitRows.length > 0) && (
          <div className="overflow-x-auto">
            <table className="w-full text-left">
              <thead className="t-label text-text-2">
                <tr className="border-b border-border">
                  <th className="py-2 pr-3 font-medium">Time (UTC)</th>
                  <th className="py-2 pr-3 font-medium" />
                  <th className="py-2 pr-3 font-medium">What happened</th>
                  <th className="py-2 pr-3 font-medium">Decided by</th>
                  <th className="py-2 pr-3 font-medium">Outcome</th>
                  <th className="py-2 font-medium">Forecast</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((x) => (
                  <tr key={x.d.id} onClick={() => setOpen(x.d.id)} className="t-body cursor-pointer border-b border-border last:border-0 hover:bg-surface-2">
                    <td className="num whitespace-nowrap py-2.5 pr-3 text-text-2">{dateShort(x.t)} {hhmmss(x.t)}</td>
                    <td className="py-2.5 pr-3 text-ai"><KindIcon k={x.d.kind} /></td>
                    <td className="py-2.5 pr-3 text-text-1">
                      {x.d.sentence}
                      {(x.d.status === "rejected" || x.d.status === "failed") && <div className="t-cap text-text-3">{x.d.did.execution}</div>}
                    </td>
                    <td className="py-2.5 pr-3"><Chip tone="ai" title={x.d.decided_by.detail}>{x.d.decided_by.label}</Chip></td>
                    <td className="py-2.5 pr-3">
                      {x.d.status === "rejected" || x.d.status === "failed" ? (
                        <Chip tone="neutral" title={x.d.did.execution}><Ban size={13} />Refused</Chip>
                      ) : (
                        <OutcomeChip o={x.verified?.outcome ?? (x.executing ? { state: "checking", label: "Checking…", text: null } : null)} mode={x.d.mode} />
                      )}
                    </td>
                    <td className="py-2.5">
                      {x.d.predicted.forecast_usable ? (
                        <Chip tone={x.d.predicted.trusted === false ? "warn" : x.d.predicted.trusted ? "ai" : "neutral"} outline>{x.d.predicted.trusted === false ? "not trusted" : x.d.predicted.trusted ? "trusted" : "no trust check"}</Chip>
                      ) : (
                        <span className="t-cap text-text-3">none</span>
                      )}
                    </td>
                  </tr>
                ))}
                {waitRows.map((p) => (
                  <tr key={`w${p.passId}`} className="t-body border-b border-border text-text-3 last:border-0">
                    <td className="num whitespace-nowrap py-2 pr-3">{dateShort(p.t)} {hhmmss(p.t)}</td>
                    <td />
                    <td className="py-2 pr-3">No change needed (check #{p.passId})</td>
                    <td className="py-2 pr-3"><span className="t-cap">{p.decidedBy?.label ?? "—"}</span></td>
                    <td />
                    <td />
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
      <DecisionDrawer id={open} onClose={() => setOpen(null)} />
    </div>
  );
}
