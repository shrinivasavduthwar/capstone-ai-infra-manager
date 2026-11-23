import { create } from "zustand";
import type { Block, Config, Decision, Ev, ForecastEv, MachineNode, Outcome, PassSummary, Pod, ReplayMeta, Tick } from "./types";

/**
 * One store for every page. Both sources feed it the SAME event messages through ingest():
 *  - live:   GET /api/stratus/history (last 30 min) then the WebSocket (/ws/events?stratus=1)
 *  - replay: a recorded run file played by the replay player (src/data/replay.ts)
 * Pages read the store and never know which source is active (except the mode flag). Nothing here invents a
 * value: a missing field stays null and the UI shows the empty state (and warns MISSING_DATA).
 */

export type Source = "live" | "replay";
export type Conn = "connecting" | "open" | "closed" | "off";
export const STEPS = ["watch", "predict", "decide", "act", "check", "explain"] as const;
export type Step = (typeof STEPS)[number];

export interface Point {
  t: number;
  v: number;
}

export interface DecisionState {
  d: Decision;
  t: number;
  executing?: { actionId: number; status: string; message?: string; t: number };
  verified?: { outcome: Outcome; t: number };
}

export interface LogItem {
  t: number;
  type: string;
  text: string;
  tone?: "ai" | "ok" | "warn" | "bad" | "neutral";
}

interface State {
  source: Source;
  conn: Conn;
  config: Config | null;
  replayMeta: ReplayMeta | null;
  clock: number; // "now" in data time (ms)
  lastMsgAt: number | null; // data time of the newest message
  lastRealMsg: number | null; // wall time of the newest message (offline detection)
  mode: string | null;
  policy: string | null;
  rps: Point[];
  p95: Point[];
  rpsLoop: Point[];
  p95Loop: Point[];
  latest: Tick & { t?: number };
  loopLatest: (Tick & { t: number }) | null;
  forecast: (ForecastEv & { t: number }) | null;
  forecasts: (ForecastEv & { t: number })[];
  capacity: Point[];
  cost: { worker_usd_per_hour: number; web_workers: number; worker_price: number; server_usd_per_hour: number; label: string; t: number } | null;
  decisions: DecisionState[];
  nodes: Record<string, MachineNode>;
  pods: Record<string, Pod>;
  infraKnown: boolean;
  infraReconstructed: boolean;
  blocks: Record<number, Block>;
  step: { step: Step | "idle"; passId: number | null; at: number; durationMs?: number } | null;
  lastPass: { t: number; passId: number } | null;
  passes: (PassSummary & { t: number })[];
  log: LogItem[];
  faults: number[];
  // actions
  reset: (keep?: Partial<State>) => void;
  ingest: (e: Ev, bulk?: boolean) => void;
  ingestMany: (es: Ev[]) => void;
  setClock: (t: number) => void;
  set: (p: Partial<State>) => void;
}

const MAX_POINTS = 4000;
const empty = () => ({
  clock: Date.now(),
  lastMsgAt: null,
  lastRealMsg: null,
  mode: null,
  policy: null,
  rps: [] as Point[],
  p95: [] as Point[],
  rpsLoop: [] as Point[],
  p95Loop: [] as Point[],
  latest: { source: "prometheus" } as Tick & { t?: number },
  loopLatest: null,
  forecast: null,
  forecasts: [] as (ForecastEv & { t: number })[],
  capacity: [] as Point[],
  cost: null,
  decisions: [] as DecisionState[],
  nodes: {} as Record<string, MachineNode>,
  pods: {} as Record<string, Pod>,
  infraKnown: false,
  infraReconstructed: false,
  blocks: {} as Record<number, Block>,
  step: null,
  lastPass: null,
  passes: [] as (PassSummary & { t: number })[],
  log: [] as LogItem[],
  faults: [] as number[],
});

const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const push = (arr: Point[], t: number, v: number | null | undefined) => {
  if (v === null || v === undefined || !Number.isFinite(v)) return arr;
  if (arr.length && arr[arr.length - 1].t === t) return [...arr.slice(0, -1), { t, v }];
  const out = arr.length && arr[arr.length - 1].t > t ? [...arr, { t, v }].sort((a, b) => a.t - b.t) : [...arr, { t, v }];
  return out.length > MAX_POINTS ? out.slice(-MAX_POINTS) : out;
};
const addLog = (log: LogItem[], it: LogItem) => [...log, it].slice(-300);

function apply(s: State, e: Ev): Partial<State> {
  const t = Date.parse(e.ts);
  const d = e.data as Record<string, unknown>;
  const p: Partial<State> = { lastMsgAt: Math.max(s.lastMsgAt ?? 0, t) };
  switch (e.type) {
    case "metrics.tick": {
      const k = d as unknown as Tick;
      if (k.source === "prometheus") {
        p.rps = push(s.rps, t, num(k.rps));
        p.p95 = push(s.p95, t, num(k.p95_ms));
        p.latest = { ...s.latest, ...Object.fromEntries(Object.entries(k).filter(([, v]) => v !== null && v !== undefined)), t };
      } else {
        p.rpsLoop = push(s.rpsLoop, t, num(k.rps));
        p.p95Loop = push(s.p95Loop, t, num(k.p95_ms));
        p.loopLatest = { ...k, t };
      }
      break;
    }
    case "mode":
      p.mode = (d.mode as string) ?? s.mode;
      p.policy = (d.policy as string) ?? s.policy;
      break;
    case "forecast.updated":
      p.forecast = { ...(d as unknown as ForecastEv), t };
      p.forecasts = [...s.forecasts, p.forecast].slice(-3000);
      break;
    case "capacity.updated":
      p.capacity = push(s.capacity, t, num(d.rps));
      break;
    case "cost.updated":
      p.cost = { ...(d as unknown as NonNullable<State["cost"]>), t };
      break;
    case "ai.step":
      p.step = { step: d.step as Step, passId: (d.passId as number) ?? null, at: t, durationMs: d.durationMs as number };
      break;
    case "ai.idle":
      p.step = { step: "idle", passId: (d.passId as number) ?? null, at: t };
      p.lastPass = { t, passId: d.passId as number };
      break;
    case "pass.summary": {
      const ps = { ...(d as unknown as PassSummary), t };
      p.passes = [...s.passes.filter((x) => x.passId !== ps.passId), ps].slice(-200);
      p.lastPass = s.lastPass && s.lastPass.t > t ? s.lastPass : { t, passId: ps.passId };
      break;
    }
    case "decision.created": {
      const dec = d as unknown as Decision;
      const others = s.decisions.filter((x) => x.d.id !== dec.id);
      const prev = s.decisions.find((x) => x.d.id === dec.id);
      p.decisions = [...others, { ...prev, d: dec, t }].sort((a, b) => a.t - b.t).slice(-500);
      p.log = addLog(s.log, { t, type: "decision", text: dec.sentence, tone: "ai" });
      break;
    }
    case "decision.executing": {
      const id = d.decisionId as number;
      p.decisions = s.decisions.map((x) =>
        x.d.id === id ? { ...x, executing: { actionId: d.actionId as number, status: d.status as string, message: d.message as string, t } } : x,
      );
      p.log = addLog(s.log, { t, type: "action", text: String(d.message ?? d.action), tone: "ai" });
      break;
    }
    case "decision.verified": {
      const id = d.decisionId as number;
      const outcome = d.outcome as Outcome;
      p.decisions = s.decisions.map((x) => (x.d.id === id ? { ...x, verified: { outcome, t } } : x));
      if (outcome?.text)
        p.log = addLog(s.log, {
          t,
          type: "check",
          text: outcome.text,
          tone: outcome.state === "worked" ? "ok" : outcome.state === "didnt" ? "warn" : "neutral",
        });
      break;
    }
    case "infra.snapshot": {
      const nodes: Record<string, MachineNode> = {};
      for (const n of (d.nodes as MachineNode[]) ?? []) nodes[n.name] = { ...n, since: t, reconstructed: !!d.reconstructed };
      const pods: Record<string, Pod> = {};
      for (const x of (d.pods as Pod[]) ?? []) pods[x.name] = { ...x, since: t };
      p.nodes = nodes;
      p.pods = pods;
      p.infraKnown = true;
      p.infraReconstructed = !!d.reconstructed;
      break;
    }
    case "usage.tick": {
      const u = (d.nodes ?? {}) as Record<string, { cpu?: number; mem?: number }>;
      const nodes = { ...s.nodes };
      let changed = false;
      for (const [name, v] of Object.entries(u))
        if (nodes[name]) {
          nodes[name] = { ...nodes[name], usage: v };
          changed = true;
        }
      if (changed) p.nodes = nodes;
      break;
    }
    case "fault.marker":
      p.faults = [...s.faults, t];
      p.log = addLog(s.log, { t, type: "fault", text: `Fault started: ${String(d.what ?? "")}`, tone: "warn" });
      break;
    case "block.created": {
      const b = d as unknown as Block;
      p.blocks = { ...s.blocks, [b.actionId]: { ...b, expired: false } };
      p.log = addLog(s.log, { t, type: "security", text: `Blocked ${b.ip}`, tone: "bad" });
      break;
    }
    case "block.expired": {
      const id = d.actionId as number;
      if (s.blocks[id]) p.blocks = { ...s.blocks, [id]: { ...s.blocks[id], expired: true } };
      break;
    }
    default: {
      if (e.type.startsWith("node.")) {
        const state = e.type.slice(5) as MachineNode["state"];
        const name = d.name as string;
        const nodes = { ...s.nodes };
        if (state === "removed") delete nodes[name];
        else
          nodes[name] = {
            ...(nodes[name] ?? { role: (d.role as MachineNode["role"]) ?? "worker", instanceType: (d.instanceType as string) ?? null }),
            name,
            state,
            since: t,
            decisionId: (d.decisionId as number) ?? null,
            reconstructed: !!d.reconstructed,
          } as MachineNode;
        p.nodes = nodes;
        p.infraKnown = true;
        p.log = addLog(s.log, { t, type: "machine", text: `Machine ${name}: ${state}`, tone: "neutral" });
      } else if (e.type.startsWith("pod.")) {
        const state = e.type.slice(4) as Pod["state"];
        const name = d.name as string;
        const pods = { ...s.pods };
        if (state === "removed") delete pods[name];
        else pods[name] = { name, node: (d.node as string) ?? pods[name]?.node ?? null, state, since: t, decisionId: (d.decisionId as number) ?? null };
        p.pods = pods;
        p.infraKnown = true;
      }
    }
  }
  return p;
}

export const useStore = create<State>((set, get) => ({
  source: "replay",
  conn: "off",
  config: null,
  replayMeta: null,
  ...empty(),
  reset: (keep) => set({ ...empty(), ...(keep ?? {}) }),
  ingest: (e) => {
    const s = get();
    const p = apply(s, e);
    if (s.source === "live") p.lastRealMsg = Date.now();
    set(p);
  },
  ingestMany: (es) => {
    // bulk (snapshot / seek): fold all events, one render
    let s = get();
    let acc: Partial<State> = {};
    for (const e of es) {
      const p = apply({ ...s, ...acc } as State, e);
      acc = { ...acc, ...p };
    }
    s = get();
    if (s.source === "live" && es.length) acc.lastRealMsg = Date.now();
    set(acc);
  },
  setClock: (t) => set({ clock: t }),
  set: (p) => set(p),
}));

// ---------- selectors / helpers ----------

export function missing(field: string) {
  // the spec's rule: never fabricate; say what is missing in the console
  if (!warned.has(field)) {
    warned.add(field);
    console.warn(`MISSING_DATA: ${field}`);
  }
}
const warned = new Set<string>();

export function valueAt(points: Point[], t: number): number | null {
  // newest point at or before t
  let lo = 0,
    hi = points.length - 1,
    best = -1;
  while (lo <= hi) {
    const m = (lo + hi) >> 1;
    if (points[m].t <= t) {
      best = m;
      lo = m + 1;
    } else hi = m - 1;
  }
  return best >= 0 ? points[best].v : null;
}

export function upTo(points: Point[], t: number): Point[] {
  let i = points.length;
  while (i > 0 && points[i - 1].t > t) i--;
  return i === points.length ? points : points.slice(0, i);
}
