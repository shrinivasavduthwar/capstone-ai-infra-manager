import { AnimatePresence, motion } from "framer-motion";
import { Server, X } from "lucide-react";
import { useShallow } from "zustand/react/shallow";
import { Card, EmptyState, Ring, Tooltip } from "@/components/ui";
import { COPY } from "@/copy/strings";
import { ago } from "@/data/format";
import { useStore } from "@/data/store";
import type { MachineNode, Pod } from "@/data/types";
import { cn } from "@/lib/utils";
import { dur, ease, layoutSpring, useMotion } from "@/motion/tokens";

function order(n: MachineNode) {
  return n.role === "server" ? 0 : n.role === "worker" ? 1 : 2;
}

function Dot({ p, clock, i }: { p: Pod; clock: number; i: number }) {
  const { reduce, d, stagger } = useMotion();
  const cls =
    p.state === "ready"
      ? "bg-system border-system"
      : p.state === "pending"
        ? "border-system bg-transparent shimmer"
        : p.state === "terminating"
          ? "border-system bg-transparent opacity-40"
          : "bg-bad-fill border-bad-fill";
  return (
    <Tooltip content={`App copy (pod) ${p.name} · ${p.state} for ${ago(clock - p.since).replace(" ago", "")}`}>
      <motion.span
        layout
        initial={{ scale: reduce ? 1 : 0.6, opacity: 0 }}
        animate={{ scale: 1, opacity: p.state === "terminating" ? 0.4 : 1, transition: { duration: d(dur.base), delay: i * stagger } }}
        exit={{ scale: reduce ? 1 : 0.6, opacity: 0, transition: { duration: d(dur.base), ease: ease.exit } }}
        className={cn("grid size-[14px] place-items-center rounded-[4px] border-2", cls)}
      >
        {p.state === "failed" && <X size={10} strokeWidth={3} className="text-on-accent" />}
      </motion.span>
    </Tooltip>
  );
}

function Bar({ label, v }: { label: string; v: number | null | undefined }) {
  return (
    <div className="flex items-center gap-2">
      <span className="t-cap w-12 text-text-3">{label}</span>
      <div className="h-1 flex-1 rounded-full bg-surface-2">
        {v !== null && v !== undefined && <div className="h-1 rounded-full bg-system" style={{ width: `${Math.round(v * 100)}%` }} />}
      </div>
      <span className="t-cap num w-9 text-right text-text-2">{v === null || v === undefined ? "—" : `${Math.round(v * 100)}%`}</span>
    </div>
  );
}

export function MachineStrip() {
  const { nodes, pods, clock, known, recon } = useStore(useShallow((s) => ({ nodes: s.nodes, pods: s.pods, clock: s.clock, known: s.infraKnown, recon: s.infraReconstructed })));
  const { d, reduce } = useMotion();
  const list = Object.values(nodes).sort((a, b) => order(a) - order(b) || a.name.localeCompare(b.name));
  let workerNo = 1;
  return (
    <Card className="h-[188px]" title="Machines and app copies" right={recon ? <span className="t-cap text-text-3">reconstructed from metrics (15 s)</span> : null}>
      {!known || !list.length ? (
        <EmptyState>{COPY.empty.noMachines}</EmptyState>
      ) : (
        <div className="flex min-h-0 flex-1 gap-3 overflow-x-auto">
          <AnimatePresence initial={false}>
            {list.map((n) => {
              const mine = Object.values(pods).filter((p) => p.node === n.name).sort((a, b) => a.name.localeCompare(b.name));
              const label = n.role === "server" ? "Machine 1 · main" : n.role === "loadgen" ? "Load generator" : `Machine ${++workerNo}`;
              return (
                <motion.div
                  key={n.name}
                  layout
                  transition={layoutSpring}
                  initial={{ x: reduce ? 0 : 24, opacity: 0 }}
                  animate={{ x: 0, opacity: n.state === "draining" ? 0.6 : 1, transition: { duration: d(0.4), ease: ease.emphasized } }}
                  exit={{ opacity: 0, scale: reduce ? 1 : 0.96, transition: { duration: d(dur.base), ease: ease.exit } }}
                  className={cn("flex h-[116px] w-[200px] shrink-0 flex-col rounded-[12px] border border-border bg-surface-2 px-3 py-2", n.state === "provisioning" && "shimmer", n.state === "notready" && "border-bad-fill")}
                >
                  <div className="flex items-center gap-1.5">
                    <Server size={14} strokeWidth={1.5} className="shrink-0 text-text-2" />
                    <span className="truncate text-[13px] font-semibold text-text-1">{label}</span>
                  </div>
                  <Tooltip content={`${n.name}${n.instanceTypeSource ? ` · type from ${n.instanceTypeSource}` : ""}`}>
                    <span className="t-cap mono truncate text-text-3">{n.instanceType ?? "—"}</span>
                  </Tooltip>
                  <div className="mt-1.5 flex min-h-0 flex-1 flex-wrap content-start gap-1.5">
                    {n.state === "provisioning" ? (
                      <span className="t-cap text-text-2">Starting… usually takes about 1–2 min</span>
                    ) : n.state === "notready" ? (
                      <span className="t-cap text-bad">Not responding — its app copies cannot serve requests</span>
                    ) : n.state === "draining" ? (
                      <span className="t-cap text-text-2">Moving app copies, then removing</span>
                    ) : n.role === "loadgen" ? (
                      <span className="t-cap text-text-3">Runs only the test traffic; not used by the app</span>
                    ) : (
                      <AnimatePresence initial={false}>
                        {mine.map((p, i) => (
                          <Dot key={p.name} p={p} clock={clock} i={i} />
                        ))}
                      </AnimatePresence>
                    )}
                  </div>
                  <div className="space-y-1">
                    <Bar label="CPU" v={n.usage?.cpu} />
                    <Bar label="Memory" v={n.usage?.mem} />
                  </div>
                </motion.div>
              );
            })}
          </AnimatePresence>
        </div>
      )}
    </Card>
  );
}

export function CapacityRings() {
  const r = useStore(
    useShallow((s) => {
      const nodes = Object.values(s.nodes).filter((n) => n.state === "ready");
      const web = nodes.filter((n) => n.role !== "loadgen");
      const cpu = web.filter((n) => n.usage?.cpu !== undefined).map((n) => n.usage!.cpu!);
      const mem = web.filter((n) => n.usage?.mem !== undefined).map((n) => n.usage!.mem!);
      const ready = s.infraKnown ? Object.values(s.pods).filter((p) => p.state === "ready").length : s.loopLatest?.ready ?? null;
      return {
        cpu: cpu.length ? cpu.reduce((a, b) => a + b, 0) / cpu.length : null,
        mem: mem.length ? mem.reduce((a, b) => a + b, 0) / mem.length : null,
        ready,
        maxPods: s.config?.max_pods ?? null,
        machines: s.infraKnown ? nodes.length : s.loopLatest?.machines ?? null,
        maxMachines: s.config?.max_machines ?? null,
      };
    }),
  );
  const pct = (v: number | null) => (v === null ? "—" : `${Math.round(v * 100)}%`);
  return (
    <Card className="h-[188px]" title="How full are we">
      <div className="grid flex-1 grid-cols-4 items-center gap-2">
        <Ring value={r.cpu} label="CPU" center={pct(r.cpu)} sub="mean CPU busy of the app's machines (node-exporter)" />
        <Ring value={r.mem} label="Memory" center={pct(r.mem)} sub="mean memory used of the app's machines" />
        <Ring value={r.ready !== null && r.maxPods ? r.ready / r.maxPods : null} label={`App copies (max ${r.maxPods ?? "—"})`} center={r.ready === null ? "—" : String(r.ready)} sub="ready app copies of the guardrail maximum" />
        <Ring value={r.machines !== null && r.maxMachines ? r.machines / r.maxMachines : null} label={`Machines (of ${r.maxMachines ?? "—"} max)`} center={r.machines === null ? "—" : String(r.machines)} sub="1 server + up to 2 workers (guardrail from config)" />
      </div>
    </Card>
  );
}
