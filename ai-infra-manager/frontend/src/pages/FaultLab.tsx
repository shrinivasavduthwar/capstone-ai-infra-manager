import { Empty, Table } from "@/components/common";
import { Badge, statusTone } from "@/components/ui/badge";
import { useData } from "@/lib/data";
import { fmtTime, paramText } from "@/lib/series";

const RECOVERY = new Set(["rollback", "restart_pod", "replace_node", "block_ip"]);

export default function FaultLab() {
  const { passes, actions } = useData();
  const failures = [...passes].reverse().filter((p) => p.summary?.failures?.length);
  const rec = [...actions].reverse().filter((a) => RECOVERY.has(a.action));
  return (
    <div className="space-y-4">
      <h2 className="text-sm font-semibold">Recovery actions</h2>
      {rec.length ? (
        <Table
          head={["Time", "Action", "Params", "By", "Status", "Verified", "Message"]}
          rows={rec.map((a) => [
            <span className="mono">{fmtTime(a.ts)}</span>,
            a.action,
            <span className="mono text-xs">{paramText(a.params)}</span>,
            a.requested_by,
            <Badge tone={statusTone(a.status)}>{a.status}</Badge>,
            a.verified ? "yes" : "no",
            <span className="text-[var(--muted)]">{a.message}</span>,
          ])}
        />
      ) : (
        <Empty>No recovery actions in this window.</Empty>
      )}
      <h2 className="text-sm font-semibold">Passes with open failures</h2>
      {failures.length ? (
        <Table
          head={["Time", "Failures"]}
          rows={failures.slice(0, 40).map((p) => [
            <span className="mono">{fmtTime(p.ts)}</span>,
            <span className="mono text-xs">{JSON.stringify(p.summary?.failures)}</span>,
          ])}
        />
      ) : (
        <Empty>No failures recorded in this window.</Empty>
      )}
    </div>
  );
}
