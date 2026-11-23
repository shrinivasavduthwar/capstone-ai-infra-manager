import { AnimatePresence, motion } from "framer-motion";
import { Check, ChevronDown, Loader2, Sparkles } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useShallow } from "zustand/react/shallow";
import { Card, Chip, EmptyState, OutcomeChip } from "@/components/ui";
import { COPY } from "@/copy/strings";
import { ago } from "@/data/format";
import { useStore, type DecisionState } from "@/data/store";
import { cn } from "@/lib/utils";
import { dur, ease, layoutSpring, useMotion } from "@/motion/tokens";

interface TStep {
  label: string;
  state: "done" | "active" | "todo" | "stop";
}

/** Progress tracker built ONLY from events: decision.created / executing / node.* / pod.* / verified. */
export function useTracker(x: DecisionState | null): TStep[] {
  const nodes = useStore((s) => s.nodes);
  const pods = useStore((s) => s.pods);
  const infraKnown = useStore((s) => s.infraKnown);
  return useMemo(() => {
      const s = { nodes, pods, infraKnown };
      if (!x) return [];
      const d = x.d;
      const steps: TStep[] = [{ label: "Decided", state: "done" }];
      if (!x.executing) {
        if (d.status === "recommended" || d.mode === "recommend") steps.push({ label: "Recommended → (not executed — recommend mode)", state: "stop" });
        else if (d.status === "rejected" || d.status === "failed") steps.push({ label: `Not executed (${d.status})`, state: "stop" });
        else if (d.status === "dry_run") steps.push({ label: "Dry run — nothing changed", state: "stop" });
        else steps.push({ label: "Waiting for the action…", state: "active" });
        return steps;
      }
      const te = x.executing.t;
      const nodesAfter = Object.values(s.nodes).filter((n) => n.since >= te - 1000);
      const target = typeof d.params.replicas === "number" ? (d.params.replicas as number) : null;
      const readyPods = Object.values(s.pods).filter((p) => p.state === "ready").length;
      const verified = !!x.verified;
      if (d.kind === "node_up" || d.kind === "replace_node") {
        const ready = nodesAfter.some((n) => n.state === "ready");
        const starting = nodesAfter.some((n) => n.state === "provisioning");
        steps.push({ label: ready ? "Machine ready" : "Machine starting", state: ready || verified ? "done" : starting || !s.infraKnown ? "active" : "active" });
      }
      if (d.kind === "node_down") steps.push({ label: "Moving app copies, then removing", state: verified || !Object.values(s.nodes).some((n) => n.state === "draining") ? "done" : "active" });
      if ((d.kind === "pods_up" || d.kind === "rollback" || d.kind === "restart_pod") && s.infraKnown) {
        const n = target ?? Object.keys(s.pods).length;
        const done = target !== null ? readyPods >= target : !Object.values(s.pods).some((p) => p.state === "pending");
        steps.push({ label: `App copies ready (${Math.min(readyPods, n)} of ${n})`, state: done || verified ? "done" : "active" });
      }
      if (d.kind === "block_ip") steps.push({ label: "Address blocked", state: "done" });
      steps.push({ label: verified ? "Checked" : "Checking", state: verified ? "done" : "active" });
      if (verified) {
        const o = x.verified!.outcome;
        steps.push({ label: o.label ?? "Not judged", state: o.state === "worked" ? "done" : "stop" });
      }
      return steps;
  }, [x, nodes, pods, infraKnown]);
}

export function Tracker({ steps }: { steps: TStep[] }) {
  const { d } = useMotion();
  return (
    <ol className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
      {steps.map((s, i) => (
        <li key={s.label + i} className="t-cap flex items-center gap-1.5">
          {i > 0 && <span className="text-text-2">→</span>}
          <span className={cn("inline-flex items-center gap-1", s.state === "done" ? "text-text-1" : s.state === "active" ? "text-ai" : s.state === "stop" ? "text-text-2" : "text-text-2")}>
            {s.state === "done" && (
              <motion.span initial={{ scale: 0.6, opacity: 0 }} animate={{ scale: 1, opacity: 1 }} transition={{ duration: d(dur.base) }}>
                <Check size={13} strokeWidth={2} />
              </motion.span>
            )}
            {s.state === "active" && <Loader2 size={13} className="animate-spin" />}
            {s.label}
          </span>
        </li>
      ))}
    </ol>
  );
}

export function WhyBlocks({ x }: { x: DecisionState }) {
  const d = x.d;
  const rows: [string, string | null][] = [
    ["Saw", d.saw.text],
    ["Predicted", d.predicted.text],
    ["Did", `${d.did.text} · ${d.did.execution}`],
    ["Expected", d.expected.text],
    ["Result", x.verified?.outcome.text ?? (x.executing ? "Checking… (judged 3 minutes after the action)" : "Not executed, so not judged.")],
  ];
  return (
    <dl className="space-y-1.5">
      {rows.map(([k, v]) => (
        <div key={k} className="grid grid-cols-[72px_1fr] gap-2">
          <dt className="t-cap text-text-2">{k}</dt>
          <dd className="t-cap text-text-1">{v ?? "—"}</dd>
        </div>
      ))}
      <div className="grid grid-cols-[72px_1fr] gap-2">
        <dt className="t-cap text-text-2">Technical</dt>
        <dd className="t-cap mono text-text-2">{d.did.technical}</dd>
      </div>
    </dl>
  );
}

export function DecisionPanel({ onOpen }: { onOpen: (id: number) => void }) {
  const ds = useStore(useShallow((s) => s.decisions.filter((x) => x.d.action !== "wait" && x.t <= s.clock).slice(-3).reverse()));
  const clock = useStore((s) => s.clock);
  const latest = ds[0] ?? null;
  const steps = useTracker(latest);
  const [why, setWhy] = useState(false);
  const loc = useLocation();
  const { d, reduce } = useMotion();
  return (
    <Card className={cn("h-[316px]", latest && clock - latest.t < 180_000 && !latest.verified && "bg-ai-soft")} title="What the AI did" icon={<Sparkles size={16} strokeWidth={1.5} className="text-ai" />}>
      {!latest ? (
        <EmptyState>{COPY.empty.noDecisions}</EmptyState>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col">
          <AnimatePresence mode="popLayout" initial={false}>
            <motion.div
              key={latest.d.id}
              layout
              initial={{ y: reduce ? 0 : -12, opacity: 0 }}
              animate={{ y: 0, opacity: 1, transition: { duration: d(0.4), ease: ease.emphasized, delay: reduce ? 0 : 0.12 } }}
              transition={layoutSpring}
              className="min-h-0 flex-1 overflow-y-auto"
            >
              <div className="t-cap mb-1 flex flex-wrap items-center gap-1.5 text-text-2">
                <span>{ago(clock - latest.t)}</span>
                <Chip tone="ai">{latest.d.decided_by.label}</Chip>
                {latest.verified && <OutcomeChip o={latest.verified.outcome} />}
              </div>
              <button onClick={() => onOpen(latest.d.id)} className="t-card text-left text-text-1 hover:underline">
                {latest.d.sentence}
              </button>
              <div className="mt-2">
                <Tracker steps={steps} />
              </div>
              {latest.verified?.outcome.text && (
                <motion.p initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: d(dur.base) }} className={cn("t-cap mt-2", latest.verified.outcome.state === "worked" ? "text-ok" : "text-warn")}>
                  {latest.verified.outcome.text}
                </motion.p>
              )}
              <button onClick={() => setWhy(!why)} className="t-label mt-2 inline-flex items-center gap-1 text-ai">
                Why? <ChevronDown size={14} className={cn("transition-transform", why && "rotate-180")} />
              </button>
              {why && (
                <div className="mt-2">
                  <WhyBlocks x={latest} />
                </div>
              )}
            </motion.div>
          </AnimatePresence>
          <ul className="mt-2 space-y-1 border-t border-border pt-2">
            {ds.slice(1).map((x) => (
              <motion.li layout transition={layoutSpring} key={x.d.id}>
                <button onClick={() => onOpen(x.d.id)} className="t-cap flex w-full items-center gap-2 text-left text-text-2 hover:text-text-1">
                  <Sparkles size={13} strokeWidth={1.5} className="shrink-0 text-ai" />
                  <span className="min-w-0 flex-1 truncate">{x.d.sentence}</span>
                  <span className="shrink-0 text-text-2">{ago(clock - x.t)}</span>
                </button>
              </motion.li>
            ))}
          </ul>
          <Link to={"/decisions" + loc.search} className="t-label mt-2 text-system">
            All decisions →
          </Link>
        </div>
      )}
    </Card>
  );
}
