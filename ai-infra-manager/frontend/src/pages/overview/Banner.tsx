import { AnimatePresence, LayoutGroup, motion } from "framer-motion";
import { CircleCheck, Sparkles, TriangleAlert, WifiOff, XOctagon, Loader2 } from "lucide-react";
import { useNavigate, useLocation } from "react-router-dom";
import { useShallow } from "zustand/react/shallow";
import { COPY, STEP_LABEL } from "@/copy/strings";
import { ago, hhmmss } from "@/data/format";
import { useBanner, type BannerState } from "@/data/status";
import { STEPS, useStore } from "@/data/store";
import { cn } from "@/lib/utils";
import { dur, ease, layoutSpring, useMotion } from "@/motion/tokens";

const LOOK: Record<BannerState, { bg: string; fg: string; Icon: typeof CircleCheck; words: string }> = {
  healthy: { bg: "bg-ok-soft", fg: "text-ok", Icon: CircleCheck, words: COPY.banner.healthy },
  acting: { bg: "bg-ai-soft", fg: "text-ai", Icon: Sparkles, words: COPY.banner.acting },
  attention: { bg: "bg-warn-soft", fg: "text-warn", Icon: TriangleAlert, words: COPY.banner.attention },
  critical: { bg: "bg-bad-soft", fg: "text-bad", Icon: XOctagon, words: COPY.banner.critical },
  offline: { bg: "bg-surface-2", fg: "text-text-3", Icon: WifiOff, words: COPY.banner.offline },
  connecting: { bg: "bg-surface-2", fg: "text-text-3", Icon: Loader2, words: COPY.banner.connecting },
};

export function StatusBanner() {
  const { state, what } = useBanner();
  const look = LOOK[state];
  const { d } = useMotion();
  const line1 = state === "acting" ? what : what && state !== "healthy" ? `${look.words} — ${what}` : look.words;
  const facts = useStore(
    useShallow((s) => {
      const machines = Object.values(s.nodes).filter((n) => n.state === "ready").length;
      const copies = Object.values(s.pods).filter((p) => p.state === "ready").length;
      const ready = s.infraKnown ? copies : s.loopLatest?.ready ?? s.latest.ready ?? null;
      const m = s.infraKnown ? machines : s.loopLatest?.machines ?? null;
      const err = s.latest.error_pct ?? s.loopLatest?.error_pct ?? null;
      const blocked = Object.values(s.blocks).filter((b) => !b.expired && b.expiresAt && Date.parse(b.expiresAt) > s.clock).length;
      return { ready, m, err, lastPass: s.lastPass?.t ?? null, clock: s.clock, blocked, lastData: s.lastMsgAt };
    }),
  );
  const parts: string[] = [];
  if (facts.m !== null && facts.ready !== null)
    parts.push(`The AI is watching ${facts.m} ${facts.m === 1 ? "machine" : "machines"} and ${facts.ready} app ${facts.ready === 1 ? "copy" : "copies"}`);
  if (facts.err !== null) parts.push(`${facts.err.toFixed(1)}% of requests failed in the last minute`);
  if (facts.lastPass !== null) parts.push(`last check ${ago(facts.clock - facts.lastPass)}`);
  if (facts.blocked) parts.push(`blocking ${facts.blocked} ${facts.blocked === 1 ? "address" : "addresses"}`);
  if (state === "offline" && facts.lastData) parts.unshift(`showing the last update from ${hhmmss(facts.lastData)} UTC. Reconnecting…`);
  return (
    <motion.div
      animate={{ transition: { duration: d(dur.slow) } }}
      className={cn("flex h-[76px] items-center gap-4 rounded-[12px] px-5 transition-colors duration-[400ms]", look.bg)}
    >
      <AnimatePresence mode="wait" initial={false}>
        <motion.span key={state} initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: d(dur.fast) }} className={look.fg}>
          <look.Icon size={20} strokeWidth={1.5} className={state === "connecting" ? "animate-spin" : ""} />
        </motion.span>
      </AnimatePresence>
      <div className="min-w-0 flex-1">
        <AnimatePresence mode="wait" initial={false}>
          <motion.div key={line1} initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: d(dur.slow), ease: ease.standard }} className="t-status truncate text-text-1">
            {line1}
          </motion.div>
        </AnimatePresence>
        <div className="t-body truncate text-text-2">{parts.join(" · ") || "—"}</div>
      </div>
      <AiLoopStepper />
    </motion.div>
  );
}

export function AiLoopStepper() {
  const step = useStore((s) => s.step);
  const clock = useStore((s) => s.clock);
  const lastPass = useStore((s) => s.lastPass);
  const interval = useStore((s) => s.config?.loop_interval_s ?? 30);
  const nav = useNavigate();
  const loc = useLocation();
  const { reduce } = useMotion();
  // an ai.step is "current" until the next one; after ai.idle: watching until the next pass
  const current = step && step.step !== "idle" && clock - step.at < 60_000 ? step.step : null;
  const next = lastPass ? Math.round((lastPass.t + interval * 1000 - clock) / 1000) : null;
  return (
    <button onClick={() => nav("/ai-activity" + loc.search)} className="flex shrink-0 flex-col items-end gap-1" title="Open AI Activity">
      <LayoutGroup id="stepper">
        <div className="flex items-center gap-0.5">
          {STEPS.map((s) => (
            <span key={s} className={cn("t-cap relative rounded-full px-2 py-1", current === s ? "text-ai" : "text-text-3")}>
              {current === s && (
                <motion.span layoutId="ai-step" transition={reduce ? { duration: 0.12 } : layoutSpring} className="absolute inset-0 rounded-full bg-surface" style={{ boxShadow: "inset 0 0 0 1px var(--ai)" }} />
              )}
              <span className="relative">{STEP_LABEL[s]}</span>
            </span>
          ))}
        </div>
      </LayoutGroup>
      <span className="t-cap num text-text-3">
        {current ? `Step: ${STEP_LABEL[current]}` : next !== null && next >= 0 && next <= interval ? `Watching · next check in ${next} s` : lastPass ? `Watching · last check ${ago(clock - lastPass.t)}` : "Watching"}
      </span>
    </button>
  );
}
