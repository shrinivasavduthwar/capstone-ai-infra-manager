"""Fault detection scores on the 21 labelled faults of experiments/results/fault_log.csv (docs/analysis/faults.md).

    python -m experiments.analysis_faults   -> docs/analysis/faults.json + faults.csv

A. 11 faults of 2026-11-15 (faults.sh, one at a time): the LIVE failure / monitoring agents' output, recorded every
   15 s by agents/watch.py (watch_<fault>.jsonl). A fault is DETECTED when a finding of its own type appears
   ("new" list; brute force: the monitoring problem line for login failures) between the fault start and reset + 60 s.
   Time to detect = that finding's first_seen - fault start. Other new findings inside the window are listed as side
   findings (e.g. the replica_dip during a rollout). FALSE ALARM = a new finding outside every fault window
   (before the start, or > reset + 180 s), including the baseline watch.
B. 10 faults of plan (b) (2026-11-21, planb1): the in-cluster loop could NOT see Kubernetes in that run (its state /
   observation collectors failed with NoCredentialsError on all 2,693 passes), so the recorded system only had the
   log-based brute-force check. Reported two ways, labelled:
     B1 as recorded: brute force = the first block_ip proposal; every other fault = not observable.
     B2 OFFLINE REPLAY of the failure agent's metric rules on the recorded 15-s samples (planb_samples.csv): replica
        dip (available < desired for >= replica_dip_seconds = 60 s), container restarts increasing. Brute force is not
        replayed (the samples hold only the summed login-failure rate, not the per-IP app logs the detector uses). Kill-pod is caught live by the pod-replaced rule (needs pod objects),
        which the samples cannot replay. False alarms = signal episodes outside every fault window over the whole run.
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from core.config import settings

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "experiments" / "results"
OUT = ROOT / "docs" / "analysis"
MATCH = {"broken-deploy": {"crash_loop", "image_pull"}, "memory-leak": {"oom_killed"},
         "fill-disk": {"evicted_disk_full", "evicted"}, "kill-pod": {"replica_dip"},
         "stop-node": {"node_not_ready", "node_missing"}, "brute-force": {"login_failures"}}
REPLAY_MATCH = {"broken-deploy": {"restarts", "replica_dip"}, "memory-leak": {"restarts", "replica_dip"},
                "fill-disk": {"replica_dip", "restarts"}, "kill-pod": {"replica_dip"}}


def t(s) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00").replace(" ", "T"))


def faults() -> list[dict]:
    f = pd.read_csv(RES / "fault_log.csv")
    out = []
    for _, r in f.iterrows():
        end = t(r["reset_utc"]) if isinstance(r["reset_utc"], str) and r["reset_utc"] else t(r["end_utc"])
        out.append({"fault": r["fault"], "start": t(r["start_utc"]), "end": end, "watch": r["watch_file"],
                    "set": "B" if "planb" in str(r["watch_file"]) else "A"})
    return out


def watch_findings(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        x = json.loads(line)
        for n in x.get("new") or []:
            rows.append({"type": n["type"], "target": n.get("target"), "first_seen": t(n.get("first_seen") or x["time"])})
        for p in x.get("monitoring_problems") or []:
            if "login_fail" in p:
                rows.append({"type": "login_failures", "target": p, "first_seen": t(x["time"])})
    return rows


def score_a(fs: list[dict]) -> tuple[list[dict], list[dict]]:
    rows, false = [], []
    windows = [(f["start"], f["end"] + timedelta(seconds=180)) for f in fs]
    seen_files = set()
    for f in fs:
        path = RES / f["watch"]
        found = watch_findings(path)
        seen_files.add(f["watch"])
        inwin = [x for x in found if f["start"] - timedelta(seconds=2) <= x["first_seen"] <= f["end"] + timedelta(seconds=60)]
        hit = sorted((x for x in inwin if x["type"] in MATCH[f["fault"]]), key=lambda x: x["first_seen"])
        side = sorted({x["type"] for x in inwin if x["type"] not in MATCH[f["fault"]]})
        rows.append({"set": "A live (11-15)", "fault": f["fault"], "start": f["start"].isoformat(), "detected": bool(hit),
                     "ttd_s": round((hit[0]["first_seen"] - f["start"]).total_seconds(), 1) if hit else None,
                     "first_finding": hit[0]["type"] if hit else None, "side_findings": ";".join(side)})
        for x in found:
            if not any(a <= x["first_seen"] <= b for a, b in windows):
                false.append({"set": "A", "file": f["watch"], "type": x["type"], "time": x["first_seen"].isoformat()})
    base = RES / "watch_baseline.jsonl"
    if base.exists():
        for x in watch_findings(base):
            false.append({"set": "A", "file": base.name, "type": x["type"], "time": x["first_seen"].isoformat()})
    return rows, false


def score_b_recorded(fs: list[dict]) -> list[dict]:
    csv.field_size_limit(10 ** 9)
    first_block = []
    with open(RES / "planb_planb1" / "db_loop_passes.csv") as fh:
        for r in csv.DictReader(fh):
            s = json.loads(r["summary"])
            if any(p[0] == "block_ip" for p in (s.get("security") or {}).get("proposals") or []):
                first_block.append(t(r["ts"]))
    rows = []
    for f in fs:
        if f["fault"] == "brute-force":
            hit = [x for x in first_block if f["start"] <= x <= f["end"] + timedelta(seconds=60)]
            rows.append({"set": "B1 recorded (planb1)", "fault": f["fault"], "start": f["start"].isoformat(),
                         "detected": bool(hit), "ttd_s": round((min(hit) - f["start"]).total_seconds(), 1) if hit else None,
                         "first_finding": "block_ip proposal (security agent, app login logs)" if hit else None,
                         "side_findings": ""})
        else:
            rows.append({"set": "B1 recorded (planb1)", "fault": f["fault"], "start": f["start"].isoformat(),
                         "detected": None, "ttd_s": None, "first_finding": "not observable (collector NoCredentialsError)",
                         "side_findings": ""})
    return rows


def replay_signals(s: pd.DataFrame) -> list[dict]:
    s = s.copy()
    s["t"] = s["time"].map(t)
    sig = []
    need = max(1, settings.replica_dip_seconds // 15)
    dip = (s["replicas_available"] < s["replicas_spec"]).astype(int)
    run = 0
    for i, d in enumerate(dip):
        run = run + 1 if d else 0
        if run == need:
            sig.append({"type": "replica_dip", "time": s["t"].iloc[i - need + 1]})
    rs = s["restarts"].ffill().diff().fillna(0)
    for i in s.index[rs > 0]:
        sig.append({"type": "restarts", "time": s.loc[i, "t"]})
    # no login signal: the samples hold only the SUMMED Prometheus login-failure rate; the live detector uses per-IP
    # app-log counts + a failure ratio (Locust typos are ~5 %), so a summed-rate replay would not be the system
    return sig


def score_b_replay(fs: list[dict]) -> tuple[list[dict], list[dict]]:
    s = pd.read_csv(RES / "planb_planb1" / "planb_samples.csv")
    sig = replay_signals(s)
    rows, false = [], []
    windows = [(f["start"], f["end"] + timedelta(seconds=180)) for f in fs]
    for f in fs:
        if f["fault"] not in REPLAY_MATCH:
            rows.append({"set": "B2 offline replay (planb1)", "fault": f["fault"], "start": f["start"].isoformat(),
                         "detected": None, "ttd_s": None, "first_finding": "not replayable from the samples (see B1)",
                         "side_findings": ""})
            continue
        hit = sorted((x for x in sig if x["type"] in REPLAY_MATCH[f["fault"]]
                      and f["start"] <= x["time"] <= f["end"] + timedelta(seconds=60)), key=lambda x: x["time"])
        rows.append({"set": "B2 offline replay (planb1)", "fault": f["fault"], "start": f["start"].isoformat(),
                     "detected": bool(hit), "ttd_s": round((hit[0]["time"] - f["start"]).total_seconds(), 1) if hit else None,
                     "first_finding": hit[0]["type"] if hit else None, "side_findings": ""})
    t0, t1 = t(s["time"].iloc[0]), t(s["time"].iloc[-1])
    for x in sig:
        if not any(a <= x["time"] <= b for a, b in windows):
            false.append({"set": "B2", "file": "planb_samples.csv", "type": x["type"], "time": x["time"].isoformat()})
    return rows, false, round((t1 - t0).total_seconds() / 3600, 2)


def per_type(rows: list[dict]) -> list[dict]:
    out = []
    for kind in sorted({r["fault"] for r in rows}):
        rs = [r for r in rows if r["fault"] == kind and r["detected"] is not None]
        ttd = [r["ttd_s"] for r in rs if r["ttd_s"] is not None]
        out.append({"fault": kind, "observable": len(rs), "detected": sum(1 for r in rs if r["detected"]),
                    "missed": sum(1 for r in rs if not r["detected"]),
                    "mean_ttd_s": round(sum(ttd) / len(ttd), 1) if ttd else None})
    return out


def main():
    fs = faults()
    a_rows, a_false = score_a([f for f in fs if f["set"] == "A"])
    b = [f for f in fs if f["set"] == "B"]
    b1 = score_b_recorded(b)
    b2, b2_false, b2_hours = score_b_replay(b)
    OUT.mkdir(parents=True, exist_ok=True)
    allrows = a_rows + b1 + b2
    with open(OUT / "faults.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(allrows[0]))
        w.writeheader()
        w.writerows(allrows)
    out = {"faults": len(fs), "A_live_11_15": {"per_type": per_type(a_rows), "false_alarms": a_false},
           "B1_recorded_planb1": {"per_type": per_type(b1),
                                  "note": "loop state/observation collectors failed (NoCredentialsError) on all 2693 passes"},
           "B2_offline_replay_planb1": {"per_type": per_type(b2), "false_alarms": len(b2_false),
                                        "false_alarm_types": pd.Series([x["type"] for x in b2_false]).value_counts().to_dict()
                                        if b2_false else {}, "run_hours": b2_hours},
           "rows": allrows}
    (OUT / "faults.json").write_text(json.dumps(out, indent=1, default=str))
    for k in ("A_live_11_15", "B1_recorded_planb1", "B2_offline_replay_planb1"):
        print(k, json.dumps(out[k]["per_type"]))
    print("A false alarms:", len(a_false), a_false[:5])
    print("B2 false alarms:", out["B2_offline_replay_planb1"]["false_alarms"], out["B2_offline_replay_planb1"]["false_alarm_types"],
          "over", b2_hours, "h")


if __name__ == "__main__":
    main()
