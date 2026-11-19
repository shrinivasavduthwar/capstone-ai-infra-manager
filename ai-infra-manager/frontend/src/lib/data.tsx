import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api } from "./api";
import { useAuth } from "./auth";
import type { ActionRow, Pass, Replay, ReplaySession, StreamEvent } from "./types";
import { useEventStream, type WsStatus } from "./ws";

/**
 * One data source for every page.
 *  - live:   the latest recorded passes + actions from the backend, then the WebSocket stream.
 *  - replay: a recorded run (loop_passes + actions between two times) played back with a cursor,
 *            so every page works without the cluster (only the backend + Postgres are needed).
 * Pages read `passes` / `actions` / `latest` and never care which source is active.
 */
export type Source = "live" | "replay";

interface ReplayControls {
  sessions: ReplaySession[];
  session: ReplaySession | null;
  choose: (s: ReplaySession) => void;
  playing: boolean;
  setPlaying: (p: boolean) => void;
  speed: number;
  setSpeed: (s: number) => void;
  cursor: number; // index into allPasses
  setCursor: (i: number) => void;
  total: number;
  allPasses: Pass[];
}

interface DataState {
  source: Source;
  setSource: (s: Source) => void;
  passes: Pass[];
  actions: ActionRow[];
  latest: Pass | null;
  now: Date;
  ws: WsStatus;
  loading: boolean;
  error: string | null;
  replay: ReplayControls;
}

const Ctx = createContext<DataState | null>(null);
const LIVE_PASSES = 480; // 4 h at 30 s

export function DataProvider({ children }: { children: ReactNode }) {
  const { me } = useAuth();
  const [source, setSource] = useState<Source>("replay");
  const [livePasses, setLivePasses] = useState<Pass[]>([]);
  const [liveActions, setLiveActions] = useState<ActionRow[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // ---------- replay ----------
  const [sessions, setSessions] = useState<ReplaySession[]>([]);
  const [session, setSession] = useState<ReplaySession | null>(null);
  const [rec, setRec] = useState<Replay | null>(null);
  const [cursor, setCursor] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(30);

  useEffect(() => {
    if (!me) return;
    api<ReplaySession[]>("/api/replay/sessions")
      .then((ss) => {
        setSessions(ss);
        if (ss.length) setSession(ss[0]);
        // start live when the agent wrote a pass in the last 3 minutes
        const fresh = ss[0] && Date.now() - new Date(ss[0].end).getTime() < 180_000;
        setSource(fresh ? "live" : "replay");
      })
      .catch((e) => setError(String(e.message ?? e)));
  }, [me]);

  useEffect(() => {
    if (!session) return;
    setLoading(true);
    api<Replay>(`/api/replay?start=${encodeURIComponent(session.start)}&end=${encodeURIComponent(session.end)}`)
      .then((r) => {
        setRec(r);
        setCursor(r.passes.length - 1);
        setPlaying(false);
      })
      .catch((e) => setError(String(e.message ?? e)))
      .finally(() => setLoading(false));
  }, [session]);

  // playback: simulated time runs `speed` x real time; a pass is recorded every ~30 s
  const cursorRef = useRef(cursor);
  cursorRef.current = cursor;
  useEffect(() => {
    if (!playing || !rec) return;
    const t = setInterval(() => {
      const i = cursorRef.current;
      if (i >= rec.passes.length - 1) {
        setPlaying(false);
        return;
      }
      setCursor(i + 1);
    }, Math.max(30, 30_000 / speed));
    return () => clearInterval(t);
  }, [playing, speed, rec]);

  // ---------- live ----------
  useEffect(() => {
    if (!me || source !== "live") return;
    setLoading(true);
    Promise.all([api<Pass[]>(`/api/passes?limit=${LIVE_PASSES}`), api<ActionRow[]>("/api/actions?limit=300")])
      .then(([ps, as]) => {
        setLivePasses([...ps].reverse());
        setLiveActions([...as].reverse());
      })
      .catch((e) => setError(String(e.message ?? e)))
      .finally(() => setLoading(false));
  }, [me, source]);

  const onEvent = useCallback((e: StreamEvent) => {
    if (e.type === "pass") {
      setLivePasses((ps) => (ps.some((p) => p.id === e.data.id) ? ps : [...ps, e.data].slice(-LIVE_PASSES)));
    } else if (e.type === "action") {
      setLiveActions((as) => (as.some((a) => a.id === e.data.id) ? as : [...as, e.data]));
    } else if (e.type === "action_update") {
      setLiveActions((as) => as.map((a) => (a.id === e.data.id ? e.data : a)));
    }
  }, []);
  const ws = useEventStream(!!me && source === "live", onEvent);

  // ---------- unified view ----------
  const value = useMemo<DataState>(() => {
    let passes: Pass[];
    let actions: ActionRow[];
    let now: Date;
    if (source === "replay" && rec) {
      passes = rec.passes.slice(0, cursor + 1);
      const tCur = passes.length ? new Date(passes[passes.length - 1].ts).getTime() : 0;
      actions = rec.actions.filter((a) => new Date(a.ts).getTime() <= tCur + 30_000);
      now = new Date(tCur || Date.now());
    } else if (source === "live") {
      passes = livePasses;
      actions = liveActions;
      now = new Date();
    } else {
      passes = [];
      actions = [];
      now = new Date();
    }
    return {
      source,
      setSource,
      passes,
      actions,
      latest: passes.length ? passes[passes.length - 1] : null,
      now,
      ws,
      loading,
      error,
      replay: {
        sessions,
        session,
        choose: setSession,
        playing,
        setPlaying,
        speed,
        setSpeed,
        cursor,
        setCursor,
        total: rec?.passes.length ?? 0,
        allPasses: rec?.passes ?? [],
      },
    };
  }, [source, rec, cursor, livePasses, liveActions, ws, loading, error, sessions, session, playing, speed]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useData() {
  const c = useContext(Ctx);
  if (!c) throw new Error("useData outside DataProvider");
  return c;
}
