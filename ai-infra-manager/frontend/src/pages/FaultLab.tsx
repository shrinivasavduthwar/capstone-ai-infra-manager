import { FlaskConical, Play, Timer, XCircle } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Answer, Button, Card, Chip, EmptyState, Skeleton } from "@/components/ui";
import { mmss } from "@/data/format";
import { listReplays, loadReplay } from "@/data/sources";
import results from "@/data/results.json";
import type { ReplayMeta } from "@/data/types";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

interface Side {
  status: string;
  recovered: boolean;
  ttr_s: number | null;
  sla_s_10min: number;
  unavailable_pod_s_10min: number;
  errors_5xx_mean: number;
  flagged: boolean;
  actions: { action: string; after_s: number; id: number }[];
  replay: string;
}
interface FinalFault { fault: string; title: string; recovered_when: string; ours: Side; plain: Side }
const FF = (results as unknown as { final_faults: { source: string; window_s: number; poll_s: number; candidate: string; faults: FinalFault[] } | null }).final_faults;
const ACTION_WORDS: Record<string, string> = { block_ip: "blocked the address", rollback: "rolled back", replace_node: "replaced the machine", restart_pod: "restarted an app copy" };

function SideCol({ label, x, ours, onReplay, available }: { label: string; x: Side; ours: boolean; onReplay: () => void; available: boolean }) {
  return (
    <div className={cn("rounded-[10px] border p-3", ours ? "border-ai/40 bg-ai-soft" : "border-border")}>
      <div className="t-label text-text-2">{label}</div>
      {x.recovered ? (
        <div className={cn("t-hero num", ours ? "text-ok" : "text-text-1")}>{mmss((x.ttr_s ?? 0) * 1000)}</div>
      ) : (
        <div className="t-card mt-1 flex items-center gap-1.5 text-bad">
          <XCircle size={18} strokeWidth={1.75} /> Not recovered in 10 min
        </div>
      )}
      <div className="t-cap num mt-1 text-text-2">
        SLA {x.sla_s_10min} s · unavailable {x.unavailable_pod_s_10min} pod-s · 5xx {x.errors_5xx_mean}/s
      </div>
      <div className="t-cap mt-1 text-text-3">
        {ours ? (x.actions.length ? x.actions.map((a) => `${ACTION_WORDS[a.action] ?? a.action} after ${a.after_s} s (action ${a.id})`).join("; ") : "no recovery action") : "no agent: Kubernetes only"}
        {x.flagged && <Chip tone="warn" className="ml-2">flagged</Chip>}
      </div>
      <Button variant="outline" className="mt-2" disabled={!available} onClick={onReplay} title={available ? "" : "This replay has not been exported"}>
        <Play size={14} /> Replay
      </Button>
    </div>
  );
}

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
  const [runs, setRuns] = useState<ReplayMeta[]>([]);
  const nav = useNavigate();
  useEffect(() => {
    api<FaultsView>("/api/stratus/faults").then(setV).catch((e) => setErr(String(e.message ?? e)));
    listReplays().then(setRuns).catch(() => setRuns([]));
  }, []);
  async function open(file: string) {
    const r = runs.find((x) => x.file === file);
    if (!r) return;
    const t = r.fault_at ? Date.parse(r.fault_at) - 30_000 : undefined;
    await loadReplay(r, t);
    nav(`/?run=${encodeURIComponent(r.file)}`);
  }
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
      {FF && (
        <Card title="Final fault comparison: Ours vs plain Kubernetes" right={<Chip tone="ok">Final run · fault phase</Chip>}>
          <div className="grid grid-cols-2 gap-4">
            {FF.faults.map((f) => (
              <div key={f.fault} className="rounded-[12px] border border-border p-4">
                <div className="t-card flex items-center gap-2 text-text-1">
                  <FlaskConical size={16} strokeWidth={1.5} /> {f.title}
                </div>
                <div className="t-cap mb-2 text-text-3">Recovered = {f.recovered_when}</div>
                <div className="grid grid-cols-2 gap-3">
                  <SideCol label={`Ours (${FF.candidate})`} x={f.ours} ours onReplay={() => open(f.ours.replay)} available={runs.some((r) => r.file === f.ours.replay)} />
                  <SideCol label="Plain Kubernetes" x={f.plain} ours={false} onReplay={() => open(f.plain.replay)} available={runs.some((r) => r.file === f.plain.replay)} />
                </div>
              </div>
            ))}
          </div>
          <p className="t-cap mt-3 text-text-3">
            One slot per fault and condition, same steady load (60 req/s), observed for {FF.window_s / 60} min from the fault; recovery polled every {FF.poll_s} s. SLA = seconds with p95 over 300 ms; unavailable pod-s = app copies wanted but not ready, summed over 15-s samples. With the agent switched on, Ours first scaled web from 4 to 10 app copies (its normal setting with a worker) while plain Kubernetes stayed at 4, so pod-seconds are not on the same base. No slot was skipped, errored or contaminated. Source: {FF.source}.
          </p>
        </Card>
      )}
      {err && <EmptyState>Couldn't load the fault records — {err}.</EmptyState>}
      {!v && !err && <Skeleton className="h-64" />}
      {v && (
        <>
          <div className="grid grid-cols-2 gap-4">
            <div className="t-label col-span-2 text-text-2">Earlier recorded episodes (Day 4 / Day 7 tests)</div>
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
