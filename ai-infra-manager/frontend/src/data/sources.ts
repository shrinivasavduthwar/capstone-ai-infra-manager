import { useEffect, useRef } from "react";
import { api, getToken, wsUrl } from "@/lib/api";
import { useStore } from "./store";
import type { Config, Ev, ReplayMeta } from "./types";

/** Live: history snapshot + WebSocket (stratus=1). Replay: a recorded run played on a data clock. */

export async function loadConfig() {
  try {
    const c = await api<Config>("/api/stratus/config");
    useStore.getState().set({ config: c });
    return c;
  } catch {
    return null;
  }
}

// ---------------- live ----------------

export function useLiveSource(enabled: boolean) {
  useEffect(() => {
    if (!enabled) return;
    const st = useStore.getState();
    st.reset({ source: "live", conn: "connecting", replayMeta: null });
    let ws: WebSocket | null = null;
    let stop = false;
    let retry = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const clock = setInterval(() => useStore.getState().setClock(Date.now()), 1000);

    async function snapshot() {
      try {
        const h = await api<{ events: Ev[]; machines: { available: boolean; nodes: unknown[]; pods: unknown[]; source?: string } }>(
          "/api/stratus/history?minutes=30&steps=true",
        );
        if (stop) return;
        const evs = [...h.events];
        if (h.machines?.available)
          evs.unshift({
            type: "infra.snapshot",
            ts: new Date().toISOString(),
            serverTs: new Date().toISOString(),
            data: { nodes: h.machines.nodes, pods: h.machines.pods, reconstructed: h.machines.source !== "watch" },
          });
        useStore.getState().ingestMany(evs);
      } catch {
        /* the socket still connects; the banner says what is missing */
      }
    }

    function open() {
      const token = getToken();
      if (!token || stop) return;
      useStore.getState().set({ conn: "connecting" });
      ws = new WebSocket(wsUrl(`/ws/events?token=${encodeURIComponent(token)}&stratus=1`));
      ws.onopen = () => {
        retry = 0;
        useStore.getState().set({ conn: "open" });
      };
      ws.onmessage = (m) => {
        try {
          const e = JSON.parse(m.data) as Ev;
          if (e.type && e.type.includes(".") || ["mode"].includes(e.type)) useStore.getState().ingest(e);
          else useStore.getState().set({ lastRealMsg: Date.now() });
        } catch {
          /* ignore a malformed frame */
        }
      };
      ws.onclose = (ev) => {
        useStore.getState().set({ conn: "closed" });
        if (stop || ev.code === 4401) return;
        retry = Math.min(retry + 1, 5);
        timer = setTimeout(open, 500 * 2 ** retry);
      };
    }
    snapshot().then(open);
    return () => {
      stop = true;
      clearTimeout(timer);
      clearInterval(clock);
      ws?.close();
      useStore.getState().set({ conn: "off" });
    };
  }, [enabled]);
}

// ---------------- replay ----------------

interface ReplayCtl {
  events: Ev[];
  idx: number;
  t0: number;
  t1: number;
  playing: boolean;
  speed: number;
  listeners: Set<() => void>;
}

export const replay: ReplayCtl & { clock: number; pushed: number } = {
  events: [], idx: 0, t0: 0, t1: 0, playing: false, speed: 1, listeners: new Set(), clock: 0, pushed: 0,
};
const notify = () => replay.listeners.forEach((f) => f());

export async function listReplays(): Promise<ReplayMeta[]> {
  return api<ReplayMeta[]>("/api/stratus/replays");
}

export async function loadReplay(meta: ReplayMeta, at?: number) {
  const f = await api<{ meta: ReplayMeta; events: Ev[] }>(`/api/stratus/replays/${encodeURIComponent(meta.file)}`);
  replay.events = f.events;
  replay.t0 = Date.parse(f.meta.start);
  replay.t1 = Date.parse(f.meta.end);
  replay.playing = false;
  useStore.getState().reset({ source: "replay", conn: "off", replayMeta: { ...f.meta, file: meta.file } });
  // start 30 min of chart history = whatever precedes; show the first 5 minutes so the screen is not empty
  seek(at ?? Math.min(replay.t1, replay.t0 + 5 * 60_000));
}

export function seek(t: number) {
  const target = Math.max(replay.t0, Math.min(replay.t1, t));
  const st = useStore.getState();
  st.reset({ source: "replay", conn: "off", replayMeta: st.replayMeta, config: st.config });
  let i = 0;
  const batch: Ev[] = [];
  while (i < replay.events.length && Date.parse(replay.events[i].ts) <= target) batch.push(replay.events[i++]);
  replay.idx = i;
  useStore.getState().ingestMany(batch);
  replay.clock = target;
  useStore.getState().setClock(target);
  notify();
}

export function setPlaying(p: boolean) {
  replay.playing = p;
  notify();
}
export function setSpeed(s: number) {
  replay.speed = s;
  notify();
}

export function nextDecisionTime(after: number): number | null {
  for (const e of replay.events) {
    const t = Date.parse(e.ts);
    if (t > after + 500 && e.type === "decision.created") return t;
  }
  return null;
}

export function useReplayClock(enabled: boolean) {
  const last = useRef<number>(0);
  useEffect(() => {
    if (!enabled) return;
    let raf = 0;
    const tick = (now: number) => {
      raf = requestAnimationFrame(tick);
      const dt = last.current ? now - last.current : 0;
      last.current = now;
      if (!replay.playing || !replay.events.length) return;
      const st = useStore.getState();
      const t = Math.min(replay.t1, replay.clock + dt * replay.speed);
      replay.clock = t;
      const batch = [];
      while (replay.idx < replay.events.length && Date.parse(replay.events[replay.idx].ts) <= t) batch.push(replay.events[replay.idx++]);
      if (batch.length > 3) st.ingestMany(batch);
      else for (const e of batch) st.ingest(e);
      if (batch.length || now - replay.pushed > 250) {     // the data clock reaches React ~4x per second
        replay.pushed = now;
        st.setClock(t);
      }
      if (t >= replay.t1) {
        replay.playing = false;
        notify();
      }
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [enabled]);
}
