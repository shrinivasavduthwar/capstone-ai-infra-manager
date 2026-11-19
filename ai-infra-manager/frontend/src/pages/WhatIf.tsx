import { Empty } from "@/components/common";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useData } from "@/lib/data";
import { fmtTime } from "@/lib/series";

// Foundation: shows the recorded twin what-ifs (the reason line every scaling decision carries).
export default function WhatIf() {
  const { passes } = useData();
  const rows = [...passes]
    .reverse()
    .map((p) => ({ p, line: p.summary?.decision?.reasons?.find((r) => r.startsWith("digital twin")) }))
    .filter((x) => x.line);
  if (!rows.length) return <Empty>No twin what-ifs recorded in this window.</Empty>;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Recorded twin what-ifs</CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-sm">
        {rows.slice(0, 40).map(({ p, line }) => (
          <p key={p.id}>
            <span className="mono text-[var(--muted)]">{fmtTime(p.ts)}</span> {line}
          </p>
        ))}
      </CardContent>
    </Card>
  );
}
