import { Loader2, Send, ShieldCheck, Sparkles, User } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Answer, Button, Card, Chip, ConfirmDialog, OperatorButton } from "@/components/ui";
import { post } from "@/lib/api";
import { cn } from "@/lib/utils";

interface Proposal {
  action: string;
  params: Record<string, unknown>;
  title: string;
  body: string;
}
interface Reply {
  answer: string;
  cited_decision_ids: number[];
  source: string;
  grounded?: boolean;
  fallback_reason?: string;
  proposal: Proposal | null;
}

/** Where an answer came from, said plainly (an offline answer says WHY it is offline). */
function sourceLabel(r: Reply): string {
  if (r.source === "intent") return "recognised as a change request";
  if (r.source === "safety_check") return "refused by the safety check";
  if (r.source === "twin") return "digital twin estimate (simulation only — nothing is changed)";
  if (r.source === "offline") {
    const why = r.fallback_reason ?? "";
    if (/grounding check/.test(why)) return "answer from the records (the language model's answer used numbers not in the records, so it was not shown)";
    return why ? `answer from the records (language model not used: ${why})` : "answer from the records";
  }
  return `answered by ${r.source}${r.grounded ? " · numbers checked against the records" : ""}`;
}
interface Msg {
  who: "me" | "ai";
  text: string;
  reply?: Reply;
}
interface ActResult {
  status: string;
  message: string;
  action_id?: number;
  applied: boolean;
}

const SUGGEST = ["Why did the AI add a machine?", "Why was the bad version rolled back?", "Is anything at risk right now?", "What if traffic doubles?", "Scale to 6 app copies"];

function ProposalCard({ p }: { p: Proposal }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<ActResult | null>(null);
  async function go() {
    setBusy(true);
    try {
      setRes(await post<ActResult>("/api/stratus/actions", { action: p.action, params: p.params, confirm: true }));
    } catch (e) {
      setRes({ status: "error", message: String((e as Error).message), applied: false });
    }
    setBusy(false);
    setOpen(false);
  }
  return (
    <div className="mt-2 rounded-[12px] border border-border bg-surface p-3">
      <div className="t-label flex items-center gap-2 text-text-1">
        <ShieldCheck size={16} strokeWidth={1.5} className="text-system" /> Proposed action (not executed)
      </div>
      <div className="t-body mt-1 text-text-1">{p.title}</div>
      <div className="t-cap mono mt-1 text-text-3">
        {p.action} {Object.entries(p.params).map(([k, v]) => `${k}=${String(v)}`).join(" ")}
      </div>
      {!res && (
        <div className="mt-2">
          <OperatorButton variant="outline" onClick={() => setOpen(true)}>Review</OperatorButton>
        </div>
      )}
      {res && (
        <p className={cn("t-body mt-2", res.applied ? "text-ok" : "text-warn")}>
          {res.applied ? `Done: ${res.message}` : `Not done (${res.status}): ${res.message}. Nothing was changed.`}
          {res.action_id ? <span className="t-cap text-text-3"> · audit #{res.action_id}</span> : null}
        </p>
      )}
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={p.title}
        body={<>{p.body} It goes through the same guarded path as the AI's own actions: guardrails, cooldowns and the audit log (written before anything changes). If a guardrail refuses it, you will see why.</>}
        verb={p.action === "block_ip" ? "Block address" : p.action === "scale_nodes" ? (Number(p.params.delta) > 0 ? "Add machine" : "Remove machine") : p.action === "restart_pod" ? "Restart" : "Set app copies"}
        danger={p.action === "scale_nodes" && Number(p.params.delta) < 0}
        onConfirm={go}
        busy={busy}
      />
    </div>
  );
}

export default function AskAi() {
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  async function ask(text: string) {
    if (!text.trim()) return;
    setMsgs((m) => [...m, { who: "me", text }]);
    setQ("");
    setBusy(true);
    try {
      const r = await post<Reply>("/api/stratus/ask", { question: text });
      setMsgs((m) => [...m, { who: "ai", text: r.answer, reply: r }]);
    } catch (e) {
      setMsgs((m) => [...m, { who: "ai", text: `I couldn't answer — ${(e as Error).message}.` }]);
    }
    setBusy(false);
  }
  // Deep link /ask?ask=<question>&ask=<question>: asks them in order on open (demo / screenshots). Same endpoint as
  // typing; a change request still only becomes a proposed action card.
  const started = useRef(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const qs = new URLSearchParams(window.location.search).getAll("ask").map((x) => x.trim()).filter(Boolean).slice(0, 8);
    (async () => {
      for (const x of qs) await ask(x);
    })();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="space-y-4">
      <Answer>Ask about what the AI did and why. Answers are grounded in the recorded decisions; changes are only proposed, never run directly.</Answer>
      <Card className="h-[620px]">
        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto pr-1">
          {msgs.length === 0 && (
            <div className="t-body text-text-2">
              Try one of these:
              <div className="mt-2 flex flex-wrap gap-2">
                {SUGGEST.map((s) => (
                  <button key={s} onClick={() => ask(s)} className="t-label rounded-full border border-border px-3 py-1 text-text-1 hover:bg-surface-2">
                    {s}
                  </button>
                ))}
              </div>
            </div>
          )}
          {msgs.map((m, i) => (
            <div key={i} className={cn("flex gap-3", m.who === "me" && "justify-end")}>
              {m.who === "ai" && <Sparkles size={18} strokeWidth={1.5} className="mt-1 shrink-0 text-ai" />}
              <div className={cn("max-w-[75%] rounded-[12px] px-4 py-2.5", m.who === "me" ? "bg-system-soft" : "bg-surface-2")}>
                <p className="t-body whitespace-pre-wrap text-text-1">{m.text}</p>
                {m.reply && m.reply.cited_decision_ids.length > 0 && (
                  <div className="mt-2 flex flex-wrap items-center gap-1.5">
                    <span className="t-cap text-text-3">Based on:</span>
                    {m.reply.cited_decision_ids.slice(0, 8).map((id) => (
                      <Chip key={id} tone="ai">Decision #{id}</Chip>
                    ))}
                  </div>
                )}
                {m.reply && (
                  <div className="t-cap mt-1 text-text-3">
                    {sourceLabel(m.reply)}
                  </div>
                )}
                {m.reply?.proposal && <ProposalCard p={m.reply.proposal} />}
              </div>
              {m.who === "me" && <User size={18} strokeWidth={1.5} className="mt-1 shrink-0 text-text-2" />}
            </div>
          ))}
          {busy && <Loader2 size={18} className="animate-spin text-text-3" />}
        </div>
        <form
          onSubmit={(e: FormEvent) => {
            e.preventDefault();
            ask(q);
          }}
          className="mt-3 flex gap-2 border-t border-border pt-3"
        >
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Ask why, or ask for a change (it will be proposed, not run)" className="mono t-body h-10 flex-1 rounded-[8px] border border-border-strong bg-surface px-3 text-text-1" />
          <Button type="submit" disabled={busy || !q.trim()}>
            <Send size={14} /> Ask
          </Button>
        </form>
      </Card>
    </div>
  );
}
