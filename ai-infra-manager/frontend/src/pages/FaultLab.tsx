import { FlaskConical, Play, Timer } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Answer, Button, Card, Chip, EmptyState, Skeleton } from "@/components/ui";
import { mmss } from "@/data/format";
import { listReplays, loadReplay } from "@/data/sources";
import { api } from "@/lib/api";

interface Episode {
  id: string;
  title: string;
  fault: string;
  recovered_s: number;
  without_agent_s?: number;
  what: string;
  source: string;
  replay: string;
  replay_available: boolean;
}
interface FaultsView {
  live_enabled: boolean;
  live_available: boolean;
  live_why: string;
  never_from_ui: string[];
  episodes: Episode[];
}

export default function FaultLab() {
  const [v, setV] = useState<FaultsView | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const nav = useNavigate();
  useEffect(() => {
    api<FaultsView>("/api/stratus/faults").then(setV).catch((e) => setErr(String(e.message ?? e)));
  }, []);
  async function watch(e: Episode) {
    const runs = await listReplays();
    const r = runs.find((x) => x.file === e.replay);
    if (!r) return;
    const t = r.fault_at ? Date.parse(r.fault_at) - 30_000 : undefined;
    await loadReplay(r, t);
    nav(`/?run=${encodeURIComponent(r.file)}`);
  }
  return (
    <div className="space-y-4">
      <Answer>When something broke during our tests, this is how fast the AI fixed it — measured, with a replay of each.</Answer>
      {err && <EmptyState>Couldn't load the fault records — {err}.</EmptyState>}
      {!v && !err && <Skeleton className="h-64" />}
      {v && (
        <>
          <div className="grid grid-cols-2 gap-4">
            {v.episodes.map((e) => (
              <Card key={e.id} title={e.title} icon={<FlaskConical size={16} strokeWidth={1.5} />} right={<Chip tone="neutral">recorded</Chip>}>
                <div className="flex items-end gap-6">
                  <div>
                    <div className="t-label flex items-center gap-1.5 text-text-2"><Timer size={14} strokeWidth={1.5} /> Recovered in</div>
                    <div className="t-hero num text-ok">{mmss(e.recovered_s * 1000)}</div>
                  </div>
                  {e.without_agent_s && (
                    <div>
                      <div className="t-label text-text-2">Without the agent</div>
                      <div className="t-hero num text-text-3">{mmss(e.without_agent_s * 1000)}</div>
                    </div>
                  )}
                </div>
                <p className="t-body mt-3 text-text-1">{e.what}</p>
                <p className="t-cap mt-1 text-text-3">Source: {e.source}</p>
                <div className="mt-3">
                  <Button variant="outline" disabled={!e.replay_available} onClick={() => watch(e)} title={e.replay_available ? "" : "This replay has not been exported"}>
                    <Play size={14} /> Watch it in Replay
                  </Button>
                </div>
              </Card>
            ))}
          </div>
          <Card title="Break something live">
            <p className="t-body text-text-2">
              Live fault injection is {v.live_enabled ? "switched on" : "off"} (FAULT_LAB_LIVE={String(v.live_enabled)}). {v.live_why}
            </p>
            <p className="t-cap mt-2 text-text-3">
              {v.never_from_ui.join(" and ")} are never offered from the dashboard; they stay command-line experiment scripts with their own safeguards.
            </p>
          </Card>
        </>
      )}
    </div>
  );
}
