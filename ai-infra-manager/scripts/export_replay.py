"""Snapshot recorded runs into replay files for the dashboard (Stratus H6). READ-ONLY everywhere.

    REPLAY_DATABASE_URL=postgresql+psycopg://...  PROMETHEUS_URL=http://localhost:9090 \
    .venv/bin/python scripts/export_replay.py all            # every run in RUNS
    .venv/bin/python scripts/export_replay.py day7r_bad_version

Writes experiments/replays/<run>.json = {"meta": {...}, "events": [...]}: the SAME event messages the live
WebSocket sends (backend/stratus/events.py), built by the same code (backend/stratus/service.history) from:
  - loop_passes + decisions + actions (audit) of the run's window (Postgres, read-only session), or - for runs
    before loop_passes existed (Day 4) - the loop's own --out JSONL in experiments/results/,
  - Prometheus range queries (15 s): traffic, p95, app copies; node / pod state RECONSTRUCTED from
    kube-state-metrics (marked "reconstructed from metrics" - these runs have no recorded infra events).
Prometheus keeps 15 days: export before older data expires. Never writes to the DB, the cluster or results/.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine                                 # noqa: E402
from sqlalchemy.orm import sessionmaker                              # noqa: E402
from sqlalchemy.pool import StaticPool                               # noqa: E402

from backend.stratus import events as E                              # noqa: E402
from backend.stratus import prom                                     # noqa: E402
from backend.stratus import service as S                             # noqa: E402
from core.db import Action, DecisionRow, LoopPass, init_db           # noqa: E402

OUT = ROOT / "experiments" / "replays"
RES = ROOT / "experiments" / "results"


def T(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


RUNS = {
    "pilot1_c": dict(title="Pilot 1 · method c (our system)", start="2026-11-23T01:07:04Z", end="2026-11-23T02:06:43Z",
                     scenario="pilot W+D trace + spike", mode_note="autonomous, hybrid_p1",
                     source="experiments/results/pilot_pilot1 (pilot_report.json method c window)"),
    "pilot1_b": dict(title="Pilot 1 · method b (HPA + ASG target tracking)", start="2026-11-22T23:02:05Z",
                     end="2026-11-23T00:01:43Z", scenario="pilot W+D trace + spike", mode_note="baseline: no agent decisions",
                     source="experiments/results/pilot_pilot1 (method b window)"),
    "pilot1_a": dict(title="Pilot 1 · method a (threshold + ASG target tracking)", start="2026-11-22T20:57:06Z",
                     end="2026-11-22T21:56:43Z", scenario="pilot W+D trace + spike", mode_note="baseline: no agent decisions",
                     source="experiments/results/pilot_pilot1 (method a window)"),
    "day7_forecast_scaleup": dict(title="Day 7 · machine added ahead of the flash sale (forecast)",
                                  start="2026-11-19T22:45:00Z", end="2026-11-19T23:20:00Z",
                                  scenario="trace day 3 flash sale", mode_note="autonomous, hybrid_p1",
                                  source="experiments/results/day7_live.md (day 3, 22:54:27Z worker +1, lead 300 s)"),
    "day7r_bad_version": dict(title="Day 7 re-test · bad version rolled back", start="2026-11-20T11:10:00Z",
                              end="2026-11-20T11:19:00Z", scenario="fault: broken deploy", fault_at="2026-11-20T11:13:25Z",
                              mode_note="autonomous, hybrid_p1", source="experiments/results/day7_live.md (re-test b, action 225)"),
    "day7r_brute_force": dict(title="Day 7 re-test · attack blocked", start="2026-11-20T11:26:30Z",
                              end="2026-11-20T11:34:00Z", scenario="fault: brute-force logins", fault_at="2026-11-20T11:29:11Z",
                              mode_note="autonomous, hybrid_p1", source="experiments/results/day7_live.md (re-test f, action 226)"),
    "day7c_memory_leak": dict(title="Day 7 · memory leak rolled back", start="2026-11-20T12:03:30Z",
                              end="2026-11-20T12:10:00Z", scenario="fault: memory leak", fault_at="2026-11-20T12:05:33Z",
                              mode_note="autonomous, hybrid_p1", source="experiments/results/day7_live.md (fault c re-run, action 230)"),
    "day4_e_dead_node": dict(title="Day 4 e · a machine stops, replaced", start="2026-11-17T17:08:00Z",
                             end="2026-11-17T17:20:00Z", scenario="fault: stop a worker", jsonl="day4_e.jsonl",
                             fault_at="2026-11-17T17:14:08Z",
                             mode_note="autonomous, rules (Day 4)",
                             source="experiments/results/day4_live.md (e) + day4_e.jsonl (loop output)"),
    # final run (2026-11-26/27, experiments/results/pilot_final): one Ours flash-sale episode + every fault slot
    "final_c1b_r1_flash_sale": dict(title="Final · Ours (c1b) repeat 1 · worker before the flash sale",
                                    start="2026-11-27T01:40:00Z", end="2026-11-27T02:10:00Z",
                                    scenario="final trace r1 (2026-11-17) flash sale ~01:59Z", mode_note="autonomous, hybrid_p1 (frozen c1b)",
                                    source="experiments/results/pilot_final (c1b@r1 D 01:28:04Z; worker +1 01:46:13Z, action in db_actions.csv)"),
    "final_brute_force_plain": dict(title="Final fault phase · brute-force logins · plain Kubernetes",
                   start="2026-11-27T13:25:27Z", end="2026-11-27T13:37:27Z", fault_at="2026-11-27T13:26:27Z",
                   scenario="fault: brute-force logins", mode_note="plain Kubernetes: no agent decisions",
                   source="experiments/results/pilot_final (fault slot brute-force/plain, planb_events.jsonl)"),
    "final_brute_force_ours": dict(title="Final fault phase · brute-force logins · Ours",
                   start="2026-11-27T13:40:32Z", end="2026-11-27T13:52:32Z", fault_at="2026-11-27T13:41:32Z",
                   scenario="fault: brute-force logins", mode_note="Ours (c1b), autonomous",
                   source="experiments/results/pilot_final (fault slot brute-force/ours, planb_events.jsonl)"),
    "final_broken_deploy_ours": dict(title="Final fault phase · broken deploy · Ours",
                   start="2026-11-27T13:55:41Z", end="2026-11-27T14:07:41Z", fault_at="2026-11-27T13:56:41Z",
                   scenario="fault: broken deploy", mode_note="Ours (c1b), autonomous",
                   source="experiments/results/pilot_final (fault slot broken-deploy/ours, planb_events.jsonl)"),
    "final_broken_deploy_plain": dict(title="Final fault phase · broken deploy · plain Kubernetes",
                   start="2026-11-27T14:10:46Z", end="2026-11-27T14:22:46Z", fault_at="2026-11-27T14:11:46Z",
                   scenario="fault: broken deploy", mode_note="plain Kubernetes: no agent decisions",
                   source="experiments/results/pilot_final (fault slot broken-deploy/plain, planb_events.jsonl)"),
    "final_memory_leak_plain": dict(title="Final fault phase · memory leak · plain Kubernetes",
                   start="2026-11-27T14:25:55Z", end="2026-11-27T14:37:55Z", fault_at="2026-11-27T14:26:55Z",
                   scenario="fault: memory leak", mode_note="plain Kubernetes: no agent decisions",
                   source="experiments/results/pilot_final (fault slot memory-leak/plain, planb_events.jsonl)"),
    "final_memory_leak_ours": dict(title="Final fault phase · memory leak · Ours",
                   start="2026-11-27T14:41:12Z", end="2026-11-27T14:53:12Z", fault_at="2026-11-27T14:42:12Z",
                   scenario="fault: memory leak", mode_note="Ours (c1b), autonomous",
                   source="experiments/results/pilot_final (fault slot memory-leak/ours, planb_events.jsonl)"),
    "final_stop_node_ours": dict(title="Final fault phase · machine stopped · Ours",
                   start="2026-11-27T14:56:32Z", end="2026-11-27T15:08:32Z", fault_at="2026-11-27T14:57:32Z",
                   scenario="fault: machine stopped", mode_note="Ours (c1b), autonomous",
                   source="experiments/results/pilot_final (fault slot stop-node/ours, planb_events.jsonl)"),
    "final_stop_node_plain": dict(title="Final fault phase · machine stopped · plain Kubernetes",
                   start="2026-11-27T15:12:09Z", end="2026-11-27T15:24:09Z", fault_at="2026-11-27T15:13:09Z",
                   scenario="fault: machine stopped", mode_note="plain Kubernetes: no agent decisions",
                   source="experiments/results/pilot_final (fault slot stop-node/plain, planb_events.jsonl)"),
}


def jsonl_session(path: Path, pg_session, t0, t1):
    """Day 4: loop_passes did not exist yet. Load the loop's --out lines (same summary JSON) into an in-memory DB,
    with the audit rows of the window copied from Postgres (read)."""
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    init_db(eng)
    sf = sessionmaker(bind=eng, expire_on_commit=False)
    with sf() as s:
        acts = pg_session.query(Action).filter(Action.ts >= t0 - timedelta(minutes=5), Action.ts <= t1).all()
        dids = set()
        for line in open(path):
            try:
                summ = json.loads(line)
            except ValueError:
                continue
            ts = T(summ["time"])
            d = summ.get("decision") or {}
            if d.get("id") and d["id"] not in dids:
                dids.add(d["id"])
                s.add(DecisionRow(id=d["id"], ts=ts, action=d.get("action", "wait"), params=d.get("params") or {},
                                  reasons=d.get("reasons") or [], policy=summ.get("policy") or "rules",
                                  mode=d.get("mode") or "autonomous"))
            s.flush()
            s.add(LoopPass(ts=ts, decision_id=d.get("id"), policy=summ.get("policy") or "rules",
                           mode=d.get("mode") or "autonomous", pass_ms=(summ.get("timings") or {}).get("pass_ms"),
                           decide_ms=(summ.get("timings") or {}).get("decision"), summary=summ))
        for a in acts:
            if a.decision_id and a.decision_id not in dids:
                a_did = None
            else:
                a_did = a.decision_id
            s.add(Action(id=a.id, ts=a.ts, decision_id=a_did, action=a.action, params=a.params,
                         requested_by=a.requested_by, mode=a.mode, dry_run=a.dry_run, status=a.status,
                         message=a.message, verified=a.verified, before=a.before, after=a.after, s3_key=a.s3_key))
        s.commit()
    return sf


def export(name: str, pg_factory) -> dict:
    r = RUNS[name]
    t0, t1 = T(r["start"]), T(r["end"])
    now = datetime.now(timezone.utc)
    series = prom.series(t0.timestamp(), t1.timestamp(), 15)
    infra = prom.infra_range(t0.timestamp(), t1.timestamp(), 15)
    with pg_factory() as pg:
        if r.get("jsonl"):
            sf = jsonl_session(RES / r["jsonl"], pg, t0, t1)
            with sf() as s:
                evs = S.history(s, t0, t1, now, include_steps=True, prom_series=series)
                n_pass = s.query(LoopPass).count()
        else:
            evs = S.history(pg, t0, t1, now, include_steps=True, prom_series=series)
            n_pass = pg.query(LoopPass).filter(LoopPass.ts >= t0, LoopPass.ts <= t1).count()
    init = infra["initial"]
    evs.append(E.ev("infra.snapshot", datetime.fromtimestamp(init["t"], timezone.utc),
                    {"nodes": init["nodes"], "pods": init["pods"], "reconstructed": True}))
    for t, kind, d in infra["events"]:
        evs.append(E.ev(kind, datetime.fromtimestamp(t, timezone.utc), {**d, "reconstructed": True}))
    for t, nodes in prom.usage_range(t0.timestamp(), t1.timestamp(), 15):
        evs.append(E.ev("usage.tick", datetime.fromtimestamp(t, timezone.utc), {"nodes": nodes}))
    if r.get("fault_at"):
        evs.append(E.ev("fault.marker", r["fault_at"], {"what": r["scenario"]}))
    evs.sort(key=lambda e: (e["ts"], 0 if e["type"] == "infra.snapshot" else 1))
    decisions = [e for e in evs if e["type"] == "decision.created"]
    meta = {"run": name, "title": r["title"], "scenario": r["scenario"], "start": E.iso(t0), "end": E.iso(t1),
            "duration_s": round((t1 - t0).total_seconds()), "mode_note": r["mode_note"], "source": r["source"],
            "passes": n_pass, "decisions": len(decisions), "fault_at": r.get("fault_at"),
            "infra": "reconstructed from metrics (kube-state-metrics, 15 s)",
            "traffic": "Prometheus, 15 s" if series.get("rps") else "loop passes only",
            "exported_at": E.iso(now), "events": len(evs)}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.json").write_text(json.dumps({"meta": meta, "events": evs}, separators=(",", ":"), default=str))
    return meta


def main(argv):
    url = os.environ.get("REPLAY_DATABASE_URL")
    if not url:
        sys.exit("set REPLAY_DATABASE_URL (read-only use; e.g. a port-forward to the cluster Postgres)")
    eng = create_engine(url, pool_pre_ping=True, connect_args={"options": "-c default_transaction_read_only=on"})
    pg = sessionmaker(bind=eng, expire_on_commit=False)
    names = list(RUNS) if argv[:1] == ["all"] else argv
    for n in names:
        try:
            m = export(n, pg)
            print(f"{n:24} passes {m['passes']:4}  decisions {m['decisions']:3}  events {m['events']:6}  traffic: {m['traffic']}")
        except Exception as e:
            print(f"{n:24} FAILED: {type(e).__name__}: {str(e)[:200]}")
            if os.environ.get("REPLAY_TRACEBACK"):
                import traceback
                traceback.print_exc()


if __name__ == "__main__":
    main(sys.argv[1:])
