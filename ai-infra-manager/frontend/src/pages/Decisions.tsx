import { useState } from "react";
import { Empty } from "@/components/common";
import { Badge, statusTone } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { useData } from "@/lib/data";
import { fmtTime, paramText } from "@/lib/series";

export default function Decisions() {
  const { passes } = useData();
  const [onlyActions, setOnly] = useState(true);
  const rows = [...passes].reverse().filter((p) => !onlyActions || (p.summary?.decision?.action ?? "wait") !== "wait");
  return (
    <div className="space-y-3">
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={onlyActions} onChange={(e) => setOnly(e.target.checked)} /> hide "wait"
      </label>
      {!rows.length && <Empty>No decisions in this window.</Empty>}
      {rows.slice(0, 80).map((p) => {
        const d = p.summary?.decision;
        return (
          <Card key={p.id}>
            <CardContent className="space-y-1.5 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className="mono text-[var(--muted)]">{fmtTime(p.ts)}</span>
                <span className="font-semibold">{d?.action}</span>
                <span className="mono text-xs">{paramText(d?.params)}</span>
                {p.summary?.scaling?.proactive && <Badge tone="accent">proactive</Badge>}
                {p.summary?.action && <Badge tone={statusTone(p.summary.action.status)}>{p.summary.action.status}</Badge>}
                <Badge>{p.policy}</Badge>
              </div>
              {d?.reasons?.map((r, i) => (
                <p key={i} className="text-[var(--muted)]">
                  {r}
                </p>
              ))}
            </CardContent>
          </Card>
        );
      })}
    </div>
  );
}
