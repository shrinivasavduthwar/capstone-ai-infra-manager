import { History, Play } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { switchSource } from "@/components/AppShell";
import { Answer, Button, Card, Chip, EmptyState, Skeleton } from "@/components/ui";
import { COPY } from "@/copy/strings";
import { dateShort, hhmm, mmss } from "@/data/format";
import { listReplays, loadReplay, setPlaying } from "@/data/sources";
import { useStore } from "@/data/store";
import type { ReplayMeta } from "@/data/types";
import { cn } from "@/lib/utils";

export default function Replay() {
  const [runs, setRuns] = useState<ReplayMeta[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const cur = useStore((s) => s.replayMeta);
  const source = useStore((s) => s.source);
  const nav = useNavigate();
  useEffect(() => {
    listReplays().then(setRuns).catch((e) => setErr(String(e.message ?? e)));
  }, []);
  async function open(r: ReplayMeta, play: boolean) {
    await loadReplay(r);
    if (play) setPlaying(true);
    nav(`/?run=${encodeURIComponent(r.file)}`);
  }
  return (
    <div className="space-y-4">
      <Answer>Watch a recorded run as if it were live: every page shows the run through the same components, driven by the recorded events.</Answer>
      <Card title="Recorded runs" icon={<History size={16} strokeWidth={1.5} />} right={source === "replay" ? <Button variant="outline" onClick={() => switchSource("live")}>Back to live</Button> : null}>
        {err && <EmptyState>Couldn't load the recorded runs — {err}.</EmptyState>}
        {!runs && !err && <Skeleton className="h-48" />}
        {runs && !runs.length && <EmptyState>{COPY.empty.noRuns}</EmptyState>}
        {runs && runs.length > 0 && (
          <table className="w-full text-left">
            <thead className="t-label text-text-2">
              <tr className="border-b border-border">
                <th className="py-2 pr-3 font-medium">Run</th>
                <th className="py-2 pr-3 font-medium">Date (UTC)</th>
                <th className="py-2 pr-3 font-medium">Scenario</th>
                <th className="py-2 pr-3 font-medium">Length</th>
                <th className="py-2 pr-3 font-medium">AI</th>
                <th className="py-2 pr-3 font-medium">Data</th>
                <th className="py-2" />
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.file} className={cn("t-body border-b border-border last:border-0", cur?.file === r.file && source === "replay" && "bg-ai-soft")}>
                  <td className="py-2.5 pr-3">
                    <div className="text-text-1">{r.title}</div>
                    <div className="t-cap text-text-3" title={r.source}>{r.source}</div>
                  </td>
                  <td className="num py-2.5 pr-3 text-text-2">{dateShort(r.start)} {hhmm(r.start)}–{hhmm(r.end)}</td>
                  <td className="py-2.5 pr-3 text-text-2">{r.scenario}</td>
                  <td className="num py-2.5 pr-3 text-text-2">{mmss(r.duration_s * 1000)}</td>
                  <td className="py-2.5 pr-3 text-text-2">
                    <div>{r.mode_note}</div>
                    <div className="t-cap text-text-3">{r.passes} checks · {r.decisions} decisions</div>
                  </td>
                  <td className="py-2.5 pr-3">
                    <div className="flex flex-col items-start gap-1">
                      <Chip tone="neutral" title={r.infra}>machines: reconstructed from metrics</Chip>
                      <Chip tone="neutral">traffic: {r.traffic}</Chip>
                    </div>
                  </td>
                  <td className="py-2.5 text-right">
                    <Button onClick={() => open(r, true)}>
                      <Play size={14} /> Play
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <p className="t-cap mt-3 text-text-3">
          Exported read-only with scripts/export_replay.py from the loop's records, the audit log and Prometheus (15-day retention). Old runs have no recorded machine events, so machines and app copies are reconstructed from kube-state-metrics at 15 s resolution. Speeds: 0.5–30×; at 5× and above pulses and staggers are skipped.
        </p>
      </Card>
    </div>
  );
}
