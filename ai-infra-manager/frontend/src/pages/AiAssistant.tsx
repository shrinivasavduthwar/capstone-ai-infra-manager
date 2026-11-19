import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { post } from "@/lib/api";

interface Answer {
  answer?: string;
  provider?: string;
  grounded?: boolean;
  cited?: unknown;
  [k: string]: unknown;
}

// Read-only: the backend's LLM answers from the records (grounding check) and never executes anything.
export default function AiAssistant() {
  const [q, setQ] = useState("");
  const [log, setLog] = useState<{ q: string; a: Answer | string }[]>([]);
  const [busy, setBusy] = useState(false);
  async function ask(e: FormEvent) {
    e.preventDefault();
    if (!q.trim()) return;
    setBusy(true);
    try {
      const a = await post<Answer>("/api/llm/why", { question: q });
      setLog((l) => [...l, { q, a }]);
    } catch (x) {
      setLog((l) => [...l, { q, a: (x as Error).message }]);
    } finally {
      setBusy(false);
      setQ("");
    }
  }
  return (
    <div className="mx-auto max-w-3xl space-y-3">
      {log.map((m, i) => (
        <Card key={i}>
          <CardContent className="space-y-2 text-sm">
            <p className="font-medium">{m.q}</p>
            <pre className="mono whitespace-pre-wrap text-xs text-[var(--muted)]">
              {typeof m.a === "string" ? m.a : JSON.stringify(m.a, null, 2)}
            </pre>
          </CardContent>
        </Card>
      ))}
      <form onSubmit={ask} className="flex gap-2">
        <input
          className="flex-1 rounded-md border border-[var(--line)] bg-[var(--panel)] px-3 py-2 text-sm"
          placeholder="Why did the agent add a worker at 21:14?"
          value={q}
          onChange={(e) => setQ(e.target.value)}
        />
        <Button disabled={busy}>{busy ? "Asking…" : "Ask"}</Button>
      </form>
    </div>
  );
}
