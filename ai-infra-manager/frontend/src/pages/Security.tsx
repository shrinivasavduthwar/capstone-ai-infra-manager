import { useEffect, useState } from "react";
import { Empty, Table } from "@/components/common";
import { Badge, statusTone } from "@/components/ui/badge";
import { api } from "@/lib/api";
import type { AgentReport } from "@/lib/types";

interface Finding {
  check?: string;
  severity?: string;
  target?: string;
  detail?: string;
}

export default function Security() {
  const [r, setR] = useState<AgentReport | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api<AgentReport | null>("/api/security").then(setR).catch((e) => setErr(e.message));
  }, []);
  if (err) return <Empty>{err}</Empty>;
  if (!r) return <Empty>No security report recorded.</Empty>;
  const list = (Array.isArray(r.findings?.findings) ? r.findings.findings : []) as Finding[];
  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2 text-sm">
        Latest report <Badge tone={statusTone(r.status)}>{r.status}</Badge> <span className="mono text-[var(--muted)]">{r.ts}</span>
      </div>
      <Table
        head={["Severity", "Check", "Target", "Detail"]}
        rows={list.map((f) => [
          <Badge tone={statusTone(f.severity === "info" ? "normal" : f.severity)}>{f.severity}</Badge>,
          f.check,
          <span className="mono text-xs">{f.target}</span>,
          <span className="text-[var(--muted)]">{f.detail}</span>,
        ])}
      />
    </div>
  );
}
