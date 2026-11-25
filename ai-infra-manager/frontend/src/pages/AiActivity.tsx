import { Background, Handle, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { motion } from "framer-motion";
import { useMemo } from "react";
import { useShallow } from "zustand/react/shallow";
import { Answer, Card, Chip, EmptyState, Tooltip } from "@/components/ui";
import { STEP_LABEL } from "@/copy/strings";
import { ago, hhmmss } from "@/data/format";
import { humanFailure } from "@/data/status";
import { STEPS, useStore, type Step } from "@/data/store";
import { cn } from "@/lib/utils";
import { dur, useMotion } from "@/motion/tokens";

const AGENTS: Record<Step, string[]> = {
  watch: ["monitoring"],
  predict: ["forecaster", "digital twin"],
  decide: ["decision · hybrid_p1", "failure", "security", "cost", "recovery"],
  act: ["actions executor"],
  check: ["verifier"],
  explain: ["template (+ LLM on request)"],
};
const NODES: Record<Step, string[]> = {
  watch: ["collect"],
  predict: ["monitoring"],
  decide: ["failure", "cost", "security", "recovery", "decision"],
  act: ["execute"],
  check: ["verify"],
  explain: ["log"],
};

interface StepData extends Record<string, unknown> {
  step: Step;
  line: string;
  current: boolean;
  ms: number | null;
}

function StepNode({ data }: NodeProps<Node<StepData>>) {
  const { d } = useMotion();
  return (
    <motion.div
      animate={{ boxShadow: data.current ? "0 0 0 2px var(--ai)" : "0 0 0 1px var(--border)" }}
      transition={{ duration: d(dur.base) }}
      className={cn("w-[180px] rounded-[12px] px-3 py-2", data.current ? "bg-ai-soft" : "bg-surface")}
    >
      <Handle type="target" position={Position.Left} className="!opacity-0" />
      <div className="flex items-center justify-between">
        <span className={cn("t-label", data.current ? "text-ai" : "text-text-1")}>{STEP_LABEL[data.step]}</span>
        {data.ms !== null && <span className="t-cap num text-text-3">{data.ms < 1000 ? `${Math.round(data.ms)} ms` : `${(data.ms / 1000).toFixed(1)} s`}</span>}
      </div>
      <div className="t-cap mt-0.5 line-clamp-2 text-text-2">{data.line}</div>
      <div className="mt-1 flex flex-wrap gap-1">
        {AGENTS[data.step].map((a) => (
          <span key={a} className="t-cap rounded-full bg-surface-2 px-1.5 text-text-3">{a}</span>
        ))}
      </div>
      <Handle type="source" position={Position.Right} className="!opacity-0" />
    </motion.div>
  );
}
const nodeTypes = { step: StepNode };

// a ring of six (ellipse)
const POS: Record<Step, { x: number; y: number }> = {
  watch: { x: 40, y: 140 },
  predict: { x: 240, y: 10 },
  decide: { x: 480, y: 10 },
  act: { x: 680, y: 140 },
  check: { x: 480, y: 270 },
  explain: { x: 240, y: 270 },
};

/** The agent's recorded reason for its status (never guessed): the backend's plain-words reason, else (older
 *  replays) the monitoring agent's own problem lines, else a note that the run did not record it. */
function chipReason(p: { agents: { reasons?: Record<string, string | null | undefined>; problems?: unknown[] } }, a: "monitoring" | "cost" | "security"): string | null {
  const r = p.agents.reasons?.[a];
  if (r) return r;
  if (a === "monitoring" && p.agents.problems) {
    return p.agents.problems.length ? p.agents.problems.map(String).join("; ") : "all measured values within their limits";
  }
  return p.agents.reasons ? null : "its findings are not part of this recording (Live shows them)";
}

export default function AiActivity() {
  const s = useStore(useShallow((x) => ({ step: x.step, passes: x.passes, clock: x.clock, log: x.log, forecast: x.forecast, mode: x.mode, decisions: x.decisions })));
  const { reduce } = useMotion();
  const last = [...s.passes].reverse().find((p) => p.t <= s.clock) ?? null;
  const current = s.step && s.step.step !== "idle" && s.clock - s.step.at < 60_000 ? (s.step.step as Step) : null;
  const lines: Record<Step, string> = useMemo(() => {
    if (!last) return { watch: "—", predict: "—", decide: "—", act: "—", check: "—", explain: "—" };
    const f = s.forecast;
    const dec = last.decision.action ?? "wait";
    const by = last.decidedBy?.label ?? "—";
    const dState = s.decisions.find((x) => x.d.id === last.decision.id);
    return {
      watch: `Read Prometheus, Kubernetes and AWS in ${((last.timings.collect ?? 0) / 1000).toFixed(1)} s · ${last.agents.failure.length ? humanFailure(last.agents.failure[0]) : "no failures"}`,
      predict: f?.usable ? (f.trusted === false ? `Forecast not trusted (${f.model})` : `Expects ~${Math.round(f.peakConservative ?? f.peak ?? 0)} req/s peak in ${Math.round((f.horizonS ?? 600) / 60)} min`) : `No forecast: ${f?.why ?? "not recorded"}`,
      decide: dec === "wait" ? "No change needed" : `${by}: ${dState?.d.sentence ?? dec}`,
      act: dec === "wait" ? "Nothing to do" : dState?.executing ? `Executed (${dState.executing.status})` : dState?.d.status === "recommended" ? "Recommended only — recommend mode" : `Not executed (${dState?.d.status ?? "?"})`,
      check: dState?.verified ? dState.verified.outcome.text ?? "Checked" : dState?.executing ? "Judged 3 min after the action" : "Watching response time",
      explain: dec === "wait" ? "Reasons recorded" : "Sentence built from the recorded numbers",
    };
  }, [last, s.forecast, s.decisions]);
  const nodes: Node<StepData>[] = STEPS.map((st) => ({
    id: st,
    type: "step",
    position: POS[st],
    data: { step: st, line: lines[st], current: current === st, ms: last ? NODES[st].reduce((a, n) => a + (last.timings[n] ?? 0), 0) || null : null },
    draggable: false,
  }));
  const edges: Edge[] = STEPS.map((st, i) => ({
    id: `${st}-${STEPS[(i + 1) % 6]}`,
    source: st,
    target: STEPS[(i + 1) % 6],
    animated: !reduce && current === st,
    style: { stroke: current === st ? "var(--ai)" : "var(--border-strong)", strokeWidth: current === st ? 2 : 1 },
  }));
  const reasoning = s.log.filter((l) => l.t <= s.clock).slice(-20).reverse();
  const recent = [...s.passes].filter((p) => p.t <= s.clock).slice(-12).reverse();
  return (
    <div className="space-y-4">
      <Answer>
        {current ? `The AI is on the ${STEP_LABEL[current]} step of check #${s.step?.passId}.` : last ? `The AI is watching; its last check was ${ago(s.clock - last.t)} (${last.decision.action === "wait" ? "no change needed" : "it acted"}).` : "No AI check is recorded for this source yet."}
      </Answer>
      <div className="grid grid-cols-12 gap-4">
        <Card className="col-span-8 h-[430px]" title="The loop: one check every 30 s" right={s.mode ? <Chip tone="ai">{s.mode === "autonomous" ? "Acting automatically" : "Recommending only"}</Chip> : null}>
          {!last ? (
            <EmptyState>No loop checks recorded yet.</EmptyState>
          ) : (
            <div className="min-h-0 flex-1">
              <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView proOptions={{ hideAttribution: true }} nodesDraggable={false} nodesConnectable={false} elementsSelectable={false} panOnDrag={false} zoomOnScroll={false} zoomOnPinch={false} zoomOnDoubleClick={false} preventScrolling={false}>
                <Background gap={24} size={1} color="var(--border)" />
              </ReactFlow>
            </div>
          )}
          <p className="t-cap mt-1 text-text-3">Steps map to the real LangGraph nodes: Watch = collect, Predict = monitoring (forecaster + anomaly; twin what-ifs run inside Decide), Decide = failure / cost / security (parallel) → recovery → decision, Act = execute (core/actions.py), Check = verify, Explain = log. Durations are the recorded node timings.</p>
        </Card>
        <Card className="col-span-4 h-[430px]" title="Live reasoning">
          {reasoning.length === 0 ? (
            <EmptyState>Nothing yet.</EmptyState>
          ) : (
            <ul className="min-h-0 flex-1 space-y-2 overflow-y-auto">
              {reasoning.map((l, i) => (
                <li key={i} className="t-cap flex gap-2">
                  <span className="num shrink-0 text-text-3">{hhmmss(l.t)}</span>
                  <span className={cn(l.tone === "ai" ? "text-ai" : l.tone === "ok" ? "text-ok" : l.tone === "warn" ? "text-warn" : l.tone === "bad" ? "text-bad" : "text-text-2")}>{l.text}</span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
      <Card title="Recent checks">
        <table className="w-full text-left">
          <thead className="t-label text-text-2">
            <tr className="border-b border-border">
              <th className="py-1.5 pr-3 font-medium">Time (UTC)</th>
              <th className="py-1.5 pr-3 font-medium">Check</th>
              <th className="py-1.5 pr-3 font-medium">Agents</th>
              <th className="py-1.5 pr-3 font-medium">Outcome</th>
              <th className="py-1.5 font-medium">Duration</th>
            </tr>
          </thead>
          <tbody>
            {recent.map((p) => (
              <tr key={p.passId} className="t-cap border-b border-border last:border-0">
                <td className="num py-1.5 pr-3 text-text-2">{hhmmss(p.t)}</td>
                <td className="num py-1.5 pr-3 text-text-3">#{p.passId}</td>
                <td className="py-1.5 pr-3">
                  <div className="flex flex-wrap gap-1">
                    {(["monitoring", "cost", "security"] as const).map((a) => {
                      const why = chipReason(p, a);
                      const text = `${a}: ${p.agents[a] ?? "—"}${why ? ` — ${why}` : ""}`;
                      return (
                        <Tooltip key={a} content={<span className="block max-w-[320px] whitespace-normal">{text}</span>}>
                          <span tabIndex={0} aria-label={text} title={text} data-testid={`chip-${a}`} className="cursor-help rounded-full outline-none focus-visible:ring-2 focus-visible:ring-[var(--system)]">
                            <Chip tone={p.agents[a] === "critical" ? "bad" : p.agents[a] === "warning" ? "warn" : "neutral"}>{a}: {p.agents[a] ?? "—"}</Chip>
                          </span>
                        </Tooltip>
                      );
                    })}
                    {p.agents.posture && (() => {
                      const text = `configuration: ${p.agents.posture} — ${p.agents.reasons?.posture ?? "account / configuration findings"} (shown apart from active threats; it does not mean an attack)`;
                      return (
                        <Tooltip content={<span className="block max-w-[320px] whitespace-normal">{text}</span>}>
                          <span tabIndex={0} aria-label={text} title={text} data-testid="chip-posture" className="cursor-help rounded-full outline-none focus-visible:ring-2 focus-visible:ring-[var(--system)]">
                            <Chip outline tone={p.agents.posture === "critical" ? "warn" : "neutral"}>configuration: {p.agents.posture}</Chip>
                          </span>
                        </Tooltip>
                      );
                    })()}
                    {p.agents.failure.length > 0 && <Chip tone="warn">failure: {p.agents.failure.length}</Chip>}
                  </div>
                </td>
                <td className="py-1.5 pr-3 text-text-1">{(p.decision.action ?? "wait") === "wait" ? <span className="text-text-3">no change</span> : <span className="text-ai">{p.decidedBy?.label}: {p.decision.action}</span>}</td>
                <td className="num py-1.5 text-text-2">{p.passMs !== null ? `${(p.passMs / 1000).toFixed(1)} s` : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </div>
  );
}
