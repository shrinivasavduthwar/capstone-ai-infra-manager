import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Empty } from "@/components/common";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useData } from "@/lib/data";
import { fmtShort, toSeries } from "@/lib/series";

export default function ForecastPage() {
  const { passes, latest } = useData();
  if (!latest) return <Empty>No recorded loop passes yet.</Empty>;
  const f = latest.summary?.monitoring?.forecast;
  const pts = toSeries(passes);
  return (
    <div className="space-y-4">
      <Card>
        <CardHeader>
          <CardTitle>Measured demand vs forecast peak (10 min ahead)</CardTitle>
        </CardHeader>
        <CardContent className="h-72">
          <ResponsiveContainer>
            <LineChart data={pts}>
              <CartesianGrid stroke="var(--line)" vertical={false} />
              <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} tickFormatter={fmtShort} stroke="var(--muted)" fontSize={11} />
              <YAxis stroke="var(--muted)" fontSize={11} />
              <Tooltip labelFormatter={(v) => fmtShort(Number(v))} />
              <Line dataKey="rps" name="measured" stroke="var(--accent)" dot={false} isAnimationActive={false} />
              <Line dataKey="fcPeak" name="forecast peak" stroke="var(--warn)" dot={false} isAnimationActive={false} />
              <Line dataKey="fcCons" name="conservative" stroke="var(--muted)" strokeDasharray="4 3" dot={false} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </CardContent>
      </Card>
      <Card>
        <CardContent className="text-sm">
          {f?.usable ? (
            <p>
              {f.model}: peak {f.rps_peak} req/s in {f.peak_in_s} s (conservative {f.demand_peak_conservative}, validation MAE at that step{" "}
              {f.val_mae_at_peak})
            </p>
          ) : (
            <p className="text-[var(--muted)]">{f?.why ?? "no forecast recorded"}</p>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
