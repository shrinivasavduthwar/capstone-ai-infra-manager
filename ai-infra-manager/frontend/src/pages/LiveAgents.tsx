import { Empty, Table } from "@/components/common";
import { Badge, statusTone } from "@/components/ui/badge";
import { useData } from "@/lib/data";
import { fmt, fmtTime } from "@/lib/series";

export default function LiveAgents() {
  const { passes } = useData();
  if (!passes.length) return <Empty>No recorded loop passes yet.</Empty>;
  const rows = [...passes].reverse().slice(0, 60);
  return (
    <Table
      head={["Time", "Monitoring", "Failure", "Cost", "Security", "Decision", "Collect ms", "Decide ms", "Pass ms"]}
      rows={rows.map((p) => {
        const s = p.summary;
        const t = s?.timings ?? {};
        return [
          <span className="mono">{fmtTime(p.ts)}</span>,
          <Badge tone={statusTone(s?.monitoring?.status)}>{s?.monitoring?.status ?? "—"}</Badge>,
          <Badge tone={s?.failures?.length ? "bad" : "good"}>{s?.failures?.length ?? 0} open</Badge>,
          <Badge tone={statusTone(s?.cost?.status)}>{fmt(s?.cost?.usd_per_hour, 4, " $/h")}</Badge>,
          <Badge tone={statusTone(s?.security?.status)}>{s?.security?.status ?? "—"}</Badge>,
          <span>
            {s?.decision?.action} {s?.scaling?.proactive && <Badge tone="accent">proactive</Badge>}
          </span>,
          <span className="mono">{fmt(t.collect, 0)}</span>,
          <span className="mono">{fmt(p.decide_ms, 1)}</span>,
          <span className="mono">{fmt(p.pass_ms, 0)}</span>,
        ];
      })}
    />
  );
}
