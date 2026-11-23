import { Download } from "lucide-react";
import { useEffect, useState } from "react";
import { Answer, Button, Card, Chip, EmptyState, Gloss, Skeleton } from "@/components/ui";
import { dateShort, hhmmss } from "@/data/format";
import { useStore } from "@/data/store";
import type { ActionRow } from "@/data/types";
import { api, getToken } from "@/lib/api";

interface View {
  items: ActionRow[];
  facets: { actors: string[]; actions: string[]; statuses: string[] };
}
const TONE: Record<string, "ok" | "warn" | "bad" | "neutral" | "ai"> = {
  success: "ok", recommended: "ai", rejected: "neutral", failed: "bad", rolled_back: "warn", pending: "warn", dry_run: "neutral",
};

export default function AuditLog() {
  const meta = useStore((s) => s.replayMeta);
  const source = useStore((s) => s.source);
  const [actor, setActor] = useState("");
  const [action, setAction] = useState("");
  const [status, setStatus] = useState("");
  const [runOnly, setRunOnly] = useState(true);
  const [v, setV] = useState<View | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const qs = new URLSearchParams({ limit: "1000" });
  if (actor) qs.set("actor", actor);
  if (action) qs.set("action", action);
  if (status) qs.set("status", status);
  if (source === "replay" && meta && runOnly) {
    qs.set("since", meta.start);
    qs.set("until", meta.end);
  }
  const q = qs.toString();
  useEffect(() => {
    setV(null);
    api<View>(`/api/stratus/audit?${q}`).then(setV).catch((e) => setErr(String(e.message ?? e)));
  }, [q]);
  async function exportCsv() {
    const r = await fetch(`/api/stratus/audit?${q}&format=csv`, { headers: { Authorization: `Bearer ${getToken() ?? ""}` } });
    const b = await r.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(b);
    a.download = "audit_log.csv";
    a.click();
    URL.revokeObjectURL(a.href);
  }
  const sel = "t-body h-9 rounded-[8px] border border-border-strong bg-surface px-2 text-text-1";
  return (
    <div className="space-y-4">
      <Answer>Everything that was requested to change, who asked, and what happened — including refused requests.</Answer>
      <div className="flex flex-wrap items-center gap-2">
        <select className={sel} value={actor} onChange={(e) => setActor(e.target.value)} aria-label="Actor">
          <option value="">All actors</option>
          {v?.facets.actors.map((x) => <option key={x}>{x}</option>)}
        </select>
        <select className={sel} value={action} onChange={(e) => setAction(e.target.value)} aria-label="Action">
          <option value="">All actions</option>
          {v?.facets.actions.map((x) => <option key={x}>{x}</option>)}
        </select>
        <select className={sel} value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Result">
          <option value="">All results</option>
          {v?.facets.statuses.map((x) => <option key={x}>{x}</option>)}
        </select>
        {source === "replay" && meta && (
          <label className="t-label flex items-center gap-2 text-text-2">
            <input type="checkbox" checked={runOnly} onChange={(e) => setRunOnly(e.target.checked)} /> Only the replayed run's time window
          </label>
        )}
        <Button variant="outline" className="ml-auto" onClick={exportCsv}>
          <Download size={14} /> Export CSV
        </Button>
      </div>
      <Card>
        {err && <EmptyState>Couldn't load the audit log — {err}.</EmptyState>}
        {!v && !err && <Skeleton className="h-64" />}
        {v && v.items.length === 0 && <EmptyState>No audit rows match these filters{source === "replay" && runOnly ? " in this run's window (this database may not hold that run)" : ""}.</EmptyState>}
        {v && v.items.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-left">
              <thead className="t-label text-text-2">
                <tr className="border-b border-border">
                  <th className="py-1.5 pr-3 font-medium">#</th>
                  <th className="py-1.5 pr-3 font-medium">Time (UTC)</th>
                  <th className="py-1.5 pr-3 font-medium">Actor</th>
                  <th className="py-1.5 pr-3 font-medium">Action</th>
                  <th className="py-1.5 pr-3 font-medium">Target / parameters</th>
                  <th className="py-1.5 pr-3 font-medium">Result</th>
                  <th className="py-1.5 pr-3 font-medium">Decision</th>
                  <th className="py-1.5 font-medium">Message</th>
                </tr>
              </thead>
              <tbody>
                {v.items.map((a) => (
                  <tr key={a.id} className="t-cap border-b border-border align-top last:border-0">
                    <td className="num py-1.5 pr-3 text-text-3">{a.id}</td>
                    <td className="num whitespace-nowrap py-1.5 pr-3 text-text-2">{dateShort(a.ts)} {hhmmss(a.ts)}</td>
                    <td className="py-1.5 pr-3 text-text-1">{a.actor ? `${a.actor} (${a.actor_role ?? "role not recorded"})` : a.requested_by === "agent" ? "AI agent" : a.requested_by === "human" ? "person (name not recorded)" : a.requested_by}</td>
                    <td className="mono py-1.5 pr-3 text-text-1">
                      <Gloss tech={a.action === "scale_pods" ? "pods" : a.action === "scale_nodes" || a.action === "replace_node" ? "nodes" : a.action === "block_ip" ? "IP block" : a.action}>{a.action}</Gloss>
                    </td>
                    <td className="mono py-1.5 pr-3 text-text-2">{Object.entries(a.params).map(([k, x]) => `${k}=${String(x)}`).join(" ")}</td>
                    <td className="py-1.5 pr-3"><Chip tone={TONE[a.status] ?? "neutral"}>{a.status}{a.verified ? " · verified" : ""}</Chip></td>
                    <td className="num py-1.5 pr-3 text-text-2">{a.decision_id ? `#${a.decision_id}` : "—"}</td>
                    <td className="max-w-[420px] py-1.5 text-text-2">{a.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
      <p className="t-cap text-text-2">Source: the Postgres actions table (write-ahead: a row is written before any change and updated after; also copied to S3). Shows up to 1,000 rows.</p>
    </div>
  );
}
