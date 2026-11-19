import { useEffect, useState } from "react";
import { Empty, Table } from "@/components/common";
import { api } from "@/lib/api";

interface Exp {
  id: number;
  name: string;
  setup: string;
  scenario: string;
  started_at: string | null;
  ended_at: string | null;
  results: Record<string, unknown>;
  notes: string;
}

export default function Experiments() {
  const [rows, setRows] = useState<Exp[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api<Exp[]>("/api/experiments").then(setRows).catch((e) => setErr(e.message));
  }, []);
  if (err) return <Empty>{err}</Empty>;
  if (!rows) return null;
  if (!rows.length) return <Empty>No experiment rows in the database yet (results so far are in experiments/results/*.md).</Empty>;
  return (
    <Table
      head={["Name", "Setup", "Scenario", "Started", "Ended"]}
      rows={rows.map((e) => [e.name, e.setup, e.scenario, e.started_at, e.ended_at])}
    />
  );
}
