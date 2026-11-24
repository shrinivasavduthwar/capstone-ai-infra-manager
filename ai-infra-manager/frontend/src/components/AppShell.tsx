import * as Tip from "@radix-ui/react-tooltip";
import { AnimatePresence, motion } from "framer-motion";
import { BookOpen, LogOut, Moon, Pause, Play, ShieldAlert, SkipForward, Sparkles, Sun } from "lucide-react";
import { Suspense, useEffect, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { COPY } from "@/copy/strings";
import { GLOSSARY } from "@/copy/glossary";
import { ago, dateShort, hhmmss } from "@/data/format";
import { listReplays, loadConfig, loadReplay, nextDecisionTime, replay, seek, setPlaying, setSpeed, useLiveSource, useReplayClock } from "@/data/sources";
import { useShallow } from "zustand/react/shallow";
import { useStore, type Source } from "@/data/store";
import type { ReplayMeta } from "@/data/types";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";
import { dur, ease, layoutSpring, useMotion, usePrefs } from "@/motion/tokens";
import { PAGES } from "@/pages/registry";
import { Chip, Drawer, Logo, Segmented, Skeleton } from "./ui";

const DEFAULT_RUN = "day7_forecast_scaleup";

/** Picks the source (live when the loop wrote a pass in the last 3 minutes, else the default recorded run). */
function useDataController() {
  const source = useStore((s) => s.source);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    (async () => {
      const urlRun = new URLSearchParams(location.search).get("run");
      const urlAt = new URLSearchParams(location.search).get("at");
      const c = await loadConfig();
      const fresh = c?.last_pass && Date.now() - Date.parse(c.last_pass) < 180_000;
      // ?live=1 opens Live even while the loop is idle (deep links, screenshots)
      const urlLive = new URLSearchParams(location.search).get("live") === "1";
      if (urlLive || (fresh && !urlRun)) useStore.getState().set({ source: "live" });
      else {
        try {
          const runs = await listReplays();
          const pick = runs.find((r) => r.file === (urlRun ?? DEFAULT_RUN)) ?? runs[0];
          if (pick) await loadReplay(pick, urlAt ? Date.parse(pick.start) + Number(urlAt) * 1000 : undefined);
        } catch {
          /* no runs: the Replay page shows the empty state */
        }
      }
      setReady(true);
    })();
  }, []);
  useLiveSource(ready && source === "live");
  useReplayClock(ready && source === "replay");
}

export async function switchSource(s: Source) {
  if (s === "live") {
    setPlaying(false);
    useStore.getState().reset({ source: "live", replayMeta: null });
    return;
  }
  const runs = await listReplays();
  const cur = useStore.getState().replayMeta;
  const pick = runs.find((r) => r.file === (cur?.file ?? DEFAULT_RUN)) ?? runs[0];
  if (pick) await loadReplay(pick);
  else useStore.getState().reset({ source: "replay" });
}

export default function AppShell() {
  useDataController();
  const loc = useLocation();
  const theme = usePrefs((s) => s.theme);
  const reduce = usePrefs((s) => s.reduce);
  const source = useStore((s) => s.source);
  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
    document.documentElement.classList.toggle("reduce-motion", reduce);
  }, [theme, reduce]);
  const page = PAGES.find((p) => p.path === loc.pathname) ?? PAGES[0];
  const { d } = useMotion();
  return (
    <Tip.Provider>
      <div className="flex h-full min-h-0 bg-canvas">
        <Sidebar />
        <div className="flex min-w-0 flex-1 flex-col">
          <TopBar title={page.title} />
          <main className="min-h-0 flex-1 overflow-y-auto">
            <AnimatePresence mode="wait">
              <motion.div
                key={loc.pathname}
                initial={{ opacity: 0, y: reduce ? 0 : 8 }}
                animate={{ opacity: 1, y: 0, transition: { duration: d(dur.base), ease: ease.standard } }}
                exit={{ opacity: 0, transition: { duration: d(dur.fast), ease: ease.exit } }}
                className="mx-auto w-full max-w-[1440px] p-6"
              >
                <Suspense fallback={<Skeleton className="h-96 w-full" />}>
                  <Outlet />
                </Suspense>
              </motion.div>
            </AnimatePresence>
          </main>
          {/* Results is a static page built from the result files: no replay clock to drive */}
          {source === "replay" && loc.pathname !== "/results" && <TransportBar />}
        </div>
      </div>
    </Tip.Provider>
  );
}

function Sidebar() {
  const { me, logout } = useAuth();
  const loc = useLocation();
  const source = useStore((s) => s.source);
  const [narrow, setNarrow] = useState(window.innerWidth < 1280);
  useEffect(() => {
    const f = () => setNarrow(window.innerWidth < 1280);
    window.addEventListener("resize", f);
    return () => window.removeEventListener("resize", f);
  }, []);
  const groups = ["Watch", "Decide", "Prove"] as const;
  return (
    <aside className={cn("flex shrink-0 flex-col border-r border-border bg-surface", narrow ? "w-16" : "w-[232px]")}>
      <div className={cn("flex items-center gap-2.5 px-4 pb-4 pt-5", narrow && "justify-center px-0")}>
        <Logo />
        {!narrow && (
          <div className="min-w-0">
            <div className="text-[15px] font-semibold leading-5 text-text-1">{COPY.product}</div>
            <div className="t-cap text-text-3">{COPY.productSub}</div>
          </div>
        )}
      </div>
      <nav className="flex-1 overflow-y-auto px-2">
        {groups.map((g) => (
          <div key={g} className="mb-3">
            {!narrow && <div className="t-cap px-3 pb-1 pt-2 text-text-3">{g}</div>}
            {PAGES.filter((p) => p.group === g).map((p) => {
              const active = loc.pathname === p.path;
              return (
                <NavLink key={p.path} to={p.path + loc.search} title={p.title} className={cn("relative flex h-9 items-center gap-2.5 rounded-[8px] px-3 text-text-2 hover:bg-surface-2", active && "text-text-1", narrow && "justify-center px-0")}>
                  {active && <motion.span layoutId="nav-indicator" transition={layoutSpring} className="absolute inset-0 rounded-[8px] bg-system-soft" />}
                  {active && <motion.span layoutId="nav-bar" transition={layoutSpring} className="absolute bottom-1.5 left-0 top-1.5 w-0.5 rounded-full bg-system" />}
                  <p.icon size={20} strokeWidth={1.5} className="relative" />
                  {!narrow && <span className="t-label relative">{p.title}</span>}
                </NavLink>
              );
            })}
          </div>
        ))}
      </nav>
      <div className={cn("space-y-3 border-t border-border p-3", narrow && "px-1")}>
        {!narrow && (
          <Segmented<Source> value={source} onChange={(s) => switchSource(s)} options={[{ value: "live", label: "Live" }, { value: "replay", label: "Replay" }]} />
        )}
        <div className="flex items-center justify-between gap-2">
          {!narrow && <Chip tone={me?.role === "viewer" ? "neutral" : "system"}>{me?.role === "viewer" ? "Viewer" : "Operator"}</Chip>}
          <button onClick={logout} className="rounded-[8px] p-1.5 text-text-2 hover:bg-surface-2" title="Sign out" aria-label="Sign out">
            <LogOut size={16} strokeWidth={1.5} />
          </button>
        </div>
        {!narrow && <div className="t-cap truncate text-text-3">{me?.username}</div>}
      </div>
    </aside>
  );
}

function TopBar({ title }: { title: string }) {
  const [gloss, setGloss] = useState(false);
  const theme = usePrefs((s) => s.theme);
  const setTheme = usePrefs((s) => s.setTheme);
  return (
    <header className="flex h-14 shrink-0 items-center gap-3 border-b border-border bg-surface px-6">
      <h1 className="t-page min-w-0 flex-1 truncate text-text-1">{title}</h1>
      <ModeChip />
      <SecurityChip />
      <SourcePill />
      <button onClick={() => setGloss(true)} className="t-label inline-flex h-9 items-center gap-1.5 rounded-[8px] px-2.5 text-text-2 hover:bg-surface-2">
        <BookOpen size={16} strokeWidth={1.5} /> Glossary
      </button>
      <button onClick={() => setTheme(theme === "light" ? "dark" : "light")} className="rounded-[8px] p-2 text-text-2 hover:bg-surface-2" aria-label="Toggle theme" title="Toggle theme">
        {theme === "light" ? <Moon size={16} strokeWidth={1.5} /> : <Sun size={16} strokeWidth={1.5} />}
      </button>
      <Drawer open={gloss} onOpenChange={setGloss} title="Glossary">
        <ReduceMotionToggle />
        <dl className="mt-4 space-y-4">
          {GLOSSARY.map((g) => (
            <div key={g.term}>
              <dt className="t-label text-text-1">
                {g.term} <span className="t-cap text-text-3">· {g.tech}</span>
              </dt>
              <dd className="t-body mt-0.5 text-text-2">{g.def}</dd>
            </div>
          ))}
        </dl>
      </Drawer>
    </header>
  );
}

function ReduceMotionToggle() {
  const reduce = usePrefs((s) => s.reduce);
  const setReduce = usePrefs((s) => s.setReduce);
  return (
    <label className="t-label flex items-center gap-2 text-text-2">
      <input type="checkbox" checked={reduce} onChange={(e) => setReduce(e.target.checked)} /> Reduce motion
    </label>
  );
}

function ModeChip() {
  const mode = useStore((s) => (s.source === "live" && !s.config?.loop_active ? s.config?.live_mode ?? s.config?.mode : s.mode ?? s.config?.live_mode) ?? null);
  const policy = useStore((s) => s.policy ?? s.config?.live_policy);
  if (!mode) return null;
  const label = COPY.mode[mode as keyof typeof COPY.mode] ?? mode;
  return (
    <Chip tone={mode === "autonomous" ? "ai" : "neutral"} title={`loop mode: ${mode} · policy: ${policy ?? "?"}`}>
      <Sparkles size={14} strokeWidth={1.5} />
      {label}
    </Chip>
  );
}

function SecurityChip() {
  const active = useStore((s) => Object.values(s.blocks).some((b) => !b.expired && b.expiresAt && Date.parse(b.expiresAt) > s.clock));
  const nav = useNavigate();
  const loc = useLocation();
  const { d } = useMotion();
  return (
    <AnimatePresence>
      {active && (
        <motion.button
          initial={{ y: -8, opacity: 0 }}
          animate={{ y: 0, opacity: 1, transition: { duration: d(dur.base) } }}
          exit={{ opacity: 0 }}
          onClick={() => nav("/security" + loc.search)}
          className="t-cap inline-flex items-center gap-1 rounded-full bg-bad-soft px-2.5 py-1 text-bad"
        >
          <ShieldAlert size={14} strokeWidth={1.5} /> Attack blocked
        </motion.button>
      )}
    </AnimatePresence>
  );
}

function SourcePill() {
  const s = useStore(useShallow((x) => ({ source: x.source, meta: x.replayMeta, clock: x.clock, lastRealMsg: x.lastRealMsg, conn: x.conn })));
  const [, force] = useState(0);
  useEffect(() => {
    const id = setInterval(() => force((n) => n + 1), 1000);
    return () => clearInterval(id);
  }, []);
  useEffect(() => {
    const f = () => force((n) => n + 1);
    replay.listeners.add(f);
    return () => void replay.listeners.delete(f);
  }, []);
  if (s.source === "replay") {
    return (
      <Chip tone="ai" className="max-w-[420px]">
        <Play size={14} strokeWidth={1.5} />
        <span className="truncate">
          Replay · {s.meta?.title ?? "no run"} · {s.meta ? `${dateShort(s.clock)} ${hhmmss(s.clock)} UTC` : ""} · {replay.speed}×
        </span>
      </Chip>
    );
  }
  const live = s.conn === "open" && s.lastRealMsg !== null && Date.now() - s.lastRealMsg < 90_000;
  return (
    <Chip tone={live ? "ok" : "neutral"}>
      <span className={cn("size-2 rounded-full", live ? "bg-ok-fill" : "bg-text-3")} />
      {live ? `Live · updated ${ago(Date.now() - (s.lastRealMsg ?? Date.now()))}` : s.conn === "connecting" ? COPY.banner.connecting : COPY.banner.offline}
    </Chip>
  );
}

const SPEEDS = [0.5, 1, 2, 5, 10, 30];

function TransportBar() {
  const meta = useStore((s) => s.replayMeta);
  const clock = useStore((s) => s.clock);
  const decisions = useStore((s) => s.decisions);
  const [, force] = useState(0);
  useEffect(() => {
    const f = () => force((n) => n + 1);
    replay.listeners.add(f);
    return () => void replay.listeners.delete(f);
  }, []);
  const [pins, setPins] = useState<{ t: number; kind: string }[]>([]);
  useEffect(() => {
    setPins(
      replay.events
        .filter((e) => e.type === "decision.created" || e.type === "fault.marker")
        .map((e) => ({ t: Date.parse(e.ts), kind: e.type === "fault.marker" ? "fault" : "decision" })),
    );
  }, [meta]);
  if (!meta) return null;
  const t0 = Date.parse(meta.start);
  const t1 = Date.parse(meta.end);
  const frac = (t: number) => Math.max(0, Math.min(1, (t - t0) / (t1 - t0)));
  return (
    <div className="flex h-14 shrink-0 items-center gap-3 border-t border-border bg-surface px-6">
      <button onClick={() => setPlaying(!replay.playing)} className="grid size-9 place-items-center rounded-full bg-ai text-on-accent" aria-label={replay.playing ? "Pause" : "Play"}>
        {replay.playing ? <Pause size={16} /> : <Play size={16} />}
      </button>
      <select value={replay.speed} onChange={(e) => setSpeed(Number(e.target.value))} className="t-label h-9 rounded-[8px] border border-border bg-surface px-2 text-text-1" aria-label="Speed">
        {SPEEDS.map((s) => (
          <option key={s} value={s}>
            {s}×
          </option>
        ))}
      </select>
      <span className="t-cap num w-16 text-text-2">{hhmmss(clock)}</span>
      <div
        className="relative h-8 flex-1 cursor-pointer"
        onClick={(e) => {
          const r = (e.currentTarget as HTMLDivElement).getBoundingClientRect();
          seek(t0 + ((e.clientX - r.left) / r.width) * (t1 - t0));
        }}
        role="slider"
        aria-label="Replay position"
        aria-valuenow={Math.round(frac(clock) * 100)}
      >
        <div className="absolute left-0 right-0 top-1/2 h-1 -translate-y-1/2 rounded-full bg-surface-2" />
        <div className="absolute left-0 top-1/2 h-1 -translate-y-1/2 rounded-full bg-ai" style={{ width: `${frac(clock) * 100}%` }} />
        {pins.map((p, i) => (
          <span
            key={i}
            title={p.kind === "fault" ? "Fault started" : "AI decision"}
            className={cn("absolute top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-surface", p.kind === "fault" ? "bg-warn-fill" : "bg-ai")}
            style={{ left: `${frac(p.t) * 100}%` }}
          />
        ))}
        <span className="absolute top-1/2 size-3.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-surface bg-ai" style={{ left: `${frac(clock) * 100}%` }} />
      </div>
      <span className="t-cap num w-16 text-right text-text-3">{hhmmss(t1)}</span>
      <button
        onClick={() => {
          const n = nextDecisionTime(clock);
          if (n) seek(n - 2000);
        }}
        className="t-label inline-flex h-9 items-center gap-1.5 rounded-[8px] px-2.5 text-text-2 hover:bg-surface-2"
        disabled={!decisions}
      >
        <SkipForward size={16} strokeWidth={1.5} /> Next decision
      </button>
    </div>
  );
}

export type { ReplayMeta };
