import { useState } from "react";
import { Empty, Table } from "@/components/common";
import { Badge, statusTone } from "@/components/ui/badge";
import { useData } from "@/lib/data";
import { fmtTime, paramText } from "@/lib/series";

export default function AuditLog() {
  const { actions } = useData();
  const [status, setStatus] = useState("all");
  const statuses = ["all", ...Array.from(new Set(actions.map((a) => a.status)))];
  const rows = [...actions].reverse().filter((a) => status === "all" || a.status === status);
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-1">
        {statuses.map((s) => (
          <button
            key={s}
            onClick={() => setStatus(s)}
            className={`rounded border px-2 py-1 text-xs ${s === status ? "border-[var(--accent)] text-[var(--accent)]" : "border-[var(--line)] text-[var(--muted)]"}`}
          >
            {s}
          </button>
        ))}
      </div>
      {!rows.length ? (
        <Empty>No actions in this window.</Empty>
      ) : (
        <Table
          head={["#", "Time", "Action", "Params", "By", "Mode", "Status", "Verified", "S3", "Message"]}
          rows={rows.map((a) => [
            <span className="mono">{a.id}</span>,
            <span className="mono">{fmtTime(a.ts)}</span>,
            a.action,
            <span className="mono text-xs">{paramText(a.params)}</span>,
            a.requested_by,
            a.mode,
            <Badge tone={statusTone(a.status)}>{a.status}</Badge>,
            a.verified ? "yes" : "—",
            <span className="mono text-[10px] text-[var(--muted)]">{a.s3_key ? "yes" : "—"}</span>,
            <span className="text-[var(--muted)]">{a.message}</span>,
          ])}
        />
      )}
    </div>
  );
}
