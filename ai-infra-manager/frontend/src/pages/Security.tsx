import { ShieldAlert, ShieldCheck } from "lucide-react";
import { useEffect, useState } from "react";
import { useShallow } from "zustand/react/shallow";
import { Answer, Card, Chip, EmptyState, Gloss } from "@/components/ui";
import { COPY } from "@/copy/strings";
import { dateShort, hhmmss, mmss } from "@/data/format";
import { useStore } from "@/data/store";
import { api } from "@/lib/api";
import { usePrefs } from "@/motion/tokens";

function Countdown({ from, to, now }: { from: number; to: number; now: number }) {
  const reduce = usePrefs((s) => s.reduce);
  const frac = Math.max(0, Math.min(1, (to - now) / (to - from)));
  const r = 10;
  const c = 2 * Math.PI * r;
  return (
    <span className="inline-flex items-center gap-2">
      <svg viewBox="0 0 24 24" className="size-6 -rotate-90">
        <circle cx="12" cy="12" r={r} fill="none" stroke="var(--border)" strokeWidth="3" />
        <circle cx="12" cy="12" r={r} fill="none" stroke="var(--bad-fill)" strokeWidth="3" strokeDasharray={c} strokeDashoffset={c * (1 - frac)} style={{ transition: reduce ? "none" : "stroke-dashoffset 1s linear" }} />
      </svg>
      <span className="num">{now < to ? `unblocks in ${mmss(to - now)}` : "expired"}</span>
    </span>
  );
}

interface SecApi {
  report: { ts: string; status: string; counts: Record<string, number> | null; findings: { rule?: string; severity?: string; message?: string; detail?: string }[]; scan: unknown } | null;
  unblock_why: string;
}

export default function Security() {
  const s = useStore(useShallow((x) => ({ blocks: x.blocks, clock: x.clock, source: x.source, log: x.log, passes: x.passes, decisions: x.decisions })));
  const [rep, setRep] = useState<SecApi | null>(null);
  useEffect(() => {
    api<SecApi>("/api/stratus/security").then(setRep).catch(() => setRep(null));
  }, []);
  const blocks = Object.values(s.blocks).filter((b) => Date.parse(b.blockedAt) <= s.clock);
  const active = blocks.filter((b) => !b.expired && b.expiresAt && Date.parse(b.expiresAt) > s.clock);
  const past = blocks.filter((b) => !active.includes(b));
  const events = s.log.filter((l) => l.t <= s.clock && (l.type === "security" || (l.type === "decision" && /Blocked|block/.test(l.text)))).slice(-5).reverse();
  const lastPass = [...s.passes].reverse().find((p) => p.t <= s.clock);
  return (
    <div className="space-y-4">
      <Answer>{active.length ? `Blocking ${active.length} ${active.length === 1 ? "address" : "addresses"} right now.` : "No address is blocked right now."}</Answer>
      <Card title="Blocked addresses" icon={<ShieldAlert size={16} strokeWidth={1.5} />}>
        {active.length === 0 ? (
          <EmptyState icon={<ShieldCheck size={20} strokeWidth={1.5} className="text-ok" />}>{COPY.empty.noAttacks.replace("in the last hour", "right now")}</EmptyState>
        ) : (
          <table className="w-full text-left">
            <thead className="t-label text-text-2">
              <tr className="border-b border-border">
                <th className="py-2 pr-3 font-medium">Address</th>
                <th className="py-2 pr-3 font-medium">Why</th>
                <th className="py-2 pr-3 font-medium">Blocked at (UTC)</th>
                <th className="py-2 font-medium">Expires</th>
              </tr>
            </thead>
            <tbody>
              {active.map((b) => (
                <tr key={b.actionId} className="t-body border-b border-border bg-bad-soft last:border-0">
                  <td className="mono py-2.5 pr-3 text-text-1">{b.ip}</td>
                  <td className="py-2.5 pr-3 text-text-1">{b.reason ?? "—"}</td>
                  <td className="num py-2.5 pr-3 text-text-2">{dateShort(b.blockedAt)} {hhmmss(b.blockedAt)}</td>
                  <td className="py-2.5 text-text-2">{b.expiresAt ? <Countdown from={Date.parse(b.blockedAt)} to={Date.parse(b.expiresAt)} now={s.clock} /> : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <p className="t-cap mt-2 text-text-3">
          No Unblock button: {rep?.unblock_why ?? "core/actions.py has no unblock action; blocks expire on their TTL"}. <Gloss tech="IP block">block_ip</Gloss> refuses requests from that address (403) until it expires.
        </p>
      </Card>
      <div className="grid grid-cols-2 gap-4">
        <Card title="Detected events">
          {events.length === 0 ? (
            <EmptyState icon={<ShieldCheck size={20} strokeWidth={1.5} className="text-ok" />}>{COPY.empty.noAttacks}</EmptyState>
          ) : (
            <ul className="space-y-2">
              {events.map((e, i) => (
                <li key={i} className="t-body flex gap-3">
                  <span className="num t-cap shrink-0 pt-0.5 text-text-3">{hhmmss(e.t)}</span>
                  <span className="text-text-1">{e.text}</span>
                </li>
              ))}
            </ul>
          )}
          {past.length > 0 && (
            <div className="mt-3 border-t border-border pt-2">
              <div className="t-label text-text-2">Recently unblocked</div>
              {past.map((b) => (
                <div key={b.actionId} className="t-cap mt-1 text-text-3">
                  <span className="mono">{b.ip}</span> · blocked {hhmmss(b.blockedAt)} · expired {b.expiresAt ? hhmmss(b.expiresAt) : "—"}
                </div>
              ))}
            </div>
          )}
        </Card>
        <Card title="Security checks">
          <div className="t-body text-text-1">
            {lastPass?.agents.posture ? "Active threats" : "Security agent status"}: {lastPass?.agents.security ? <Chip tone={lastPass.agents.security === "critical" ? "bad" : lastPass.agents.security === "warning" ? "warn" : "ok"} title={lastPass.agents.reasons?.security ?? undefined}>{lastPass.agents.security}</Chip> : "—"}
          </div>
          {lastPass?.agents.reasons?.security && (
            <p className="t-cap mt-1 text-text-2" data-testid="security-reason">Why: {lastPass.agents.reasons.security}</p>
          )}
          {lastPass?.agents.posture && (
            <div className="mt-2 t-body text-text-1" data-testid="security-posture">
              Configuration findings: <Chip outline tone={lastPass.agents.posture === "critical" ? "warn" : "neutral"}>{lastPass.agents.posture}</Chip>
              {lastPass.agents.reasons?.posture && <p className="t-cap mt-1 text-text-2">{lastPass.agents.reasons.posture}</p>}
            </div>
          )}
          <p className="t-cap mt-2 text-text-3">
            The security agent runs every check: brute-force detection from the app's login logs (sliding 10-minute window), cloud configuration checks (open security-group rules, IAM wildcards, public S3), and a background Trivy image scan cached by image digest. A known critical finding stays visible here until it is fixed by a person.
          </p>
          {s.source === "live" && rep?.report ? (
            <div className="mt-2">
              <div className="t-cap text-text-2">Last report {hhmmss(rep.report.ts)} UTC · {Object.entries(rep.report.counts ?? {}).map(([k, v]) => `${v} ${k}`).join(" · ")}</div>
              <ul className="t-cap mt-1 max-h-40 space-y-1 overflow-y-auto">
                {rep.report.findings.filter((f) => f.severity === "critical" || f.severity === "warning").slice(0, 8).map((f, i) => (
                  <li key={i} className="text-text-1">
                    <Chip tone={f.severity === "critical" ? "bad" : "warn"}>{f.severity}</Chip> {f.message ?? f.rule}
                  </li>
                ))}
              </ul>
            </div>
          ) : (
            <p className="t-cap mt-2 text-text-3">{s.source === "replay" ? "Scan details are not part of recorded runs; they are shown in Live." : "No security report recorded yet."}</p>
          )}
        </Card>
      </div>
    </div>
  );
}
