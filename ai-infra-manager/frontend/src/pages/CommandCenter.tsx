import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Empty, Stat } from "@/components/common";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useData } from "@/lib/data";
import { fmt, fmtShort, slaSeconds, toSeries } from "@/lib/series";

// Foundation version: replaced by the chosen visual direction.
export default function CommandCenter() {
  const { passes, latest } = useData();
  const pts = toSeries(passes);
  if (!latest) return <Empty>No recorded loop passes yet.</Empty>;
  const s = latest.summary;
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        <Stat label="Demand" value={fmt(s?.demand?.rps_1m, 0, " req/s")} />
        <Stat label="p95" value={s?.demand?.p95 != null ? `${Math.round(s.demand.p95 * 1000)} ms` : "—"} />
        <Stat label="Pods" value={`${s?.state?.replicas_available ?? "—"}/${s?.state?.replicas_spec ?? "—"}`} />
        <Stat label="Web workers" value={s?.state?.workers_ready ?? "—"} />
        <Stat label="SLA time" value={`${slaSeconds(pts)} s`} sub="p95 > 300 ms, in this window" />
      </div>
      <Card>
        <CardHeader>
          <CardTitle>Demand (req/s)</CardTitle>
        </CardHeader>
        <CardContent className="h-64">
          <ResponsiveContainer>
            <LineChart data={pts}>
              <CartesianGrid stroke="var(--line)" vertical={false} />
              <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} tickFormatter={fmtShort} stroke="var(--muted)" fontSize={11} />
              <YAxis stroke="var(--muted)" fontSize={11} />
              <Tooltip labelFormatter={(v) => fmtShort(Number(v))} />
              <Line dataKey="rps" stroke="var(--accent)" dot={false} isAnimationActive={false} />
              <Line dataKey="fcPeak" stroke="var(--warn)" dot={false} strokeDasharray="4 3" isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>Latest decision</CardTitle>
        </CardHeader>
        <CardContent className="space-y-1 text-sm">
          <div className="font-medium">{s?.decision?.action}</div>
          {s?.decision?.reasons?.map((r, i) => (
            <p key={i} className="text-[var(--muted)]">
              {r}
            </p>
          ))}
        </CardContent>
      </Card>
    </div>
  );
}
