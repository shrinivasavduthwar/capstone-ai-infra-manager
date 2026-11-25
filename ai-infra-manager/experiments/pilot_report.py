"""Pilot report (laptop): per method, measured day D only.

    python -m experiments.pilot_report experiments/results/pilot_<run>     -> pilot_report.json (+ printed table)

From planb_samples.csv (15-s samples with method / phase / ASG), planb_events.jsonl, asg_activities.json and the
in-cluster audit rows (db_actions.csv). SLA violation = 15 s x samples with p95 > 300 ms. Web-worker time =
15 s x samples x (ASG instances - 1 load generator). Price from .cache/prices.json (EC2 Pricing API) if present.
"""
import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent


def price():
    p = ROOT / ".cache" / "prices.json"
    try:
        d = json.loads(p.read_text())
        node = d.get("c7i-flex.large") or next(v for k, v in d.items() if "c7i" in k)
        hourly = node if isinstance(node, (int, float)) else node.get("usd_per_hour")
        return float(hourly) + 0.005 + 20 * 0.0912 / 730          # + public IPv4 + 20 GB gp3 (as day7_report)
    except Exception:
        return 0.0923


def _utc(t):
    """Parse timestamps as UTC datetimes. db_actions.csv uses '2026-11-23 01:07:12.1+00' (space, Postgres);
    planb_samples.csv uses '2026-11-23T01:07:12.1+00:00' (T). Comparing them as strings is wrong (' ' < 'T')."""
    if isinstance(t, pd.Series):
        return pd.to_datetime(t, utc=True, format="ISO8601")
    t = pd.Timestamp(t)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def agent_actions(a, frm, to):
    """Agent rows of db_actions with frm <= ts <= to, as {"<action> <status>": count}."""
    ts = _utc(a["ts"])
    w = a[(ts >= _utc(frm)) & (ts <= _utc(to)) & (a["requested_by"] == "agent")]
    return {f"{k[0]} {k[1]}": int(n) for k, n in w.groupby(["action", "status"]).size().items()}


def main(d):
    out = build(d)
    finish(Path(d), out)
    return out


def build(d) -> dict:
    """The report in memory (no file written): per run entry, D and (if present) D + tail, + agent actions."""
    d = Path(d)
    s = pd.read_csv(d / "planb_samples.csv")
    evs = [json.loads(l) for l in open(d / "planb_events.jsonl")]
    usd = price()
    out = {"price_worker_usd_per_hour": round(usd, 5), "methods": {}}
    methods = [m for m in dict.fromkeys(s["method"].dropna().tolist()) if isinstance(m, str)] if "method" in s else []
    for m in methods:
        x = s[(s.get("method") == m) & (s.get("phase") == "D")]
        if x.empty:
            continue
        out["methods"][m] = window_metrics(x, evs, usd)
        xt = s[(s.get("method") == m) & (s.get("phase").isin(["D", "tail"]))]
        if (xt["phase"] == "tail").any():                   # final protocol: primary window = D + 20-min tail
            out["methods"][m]["D_tail"] = window_metrics(xt, evs, usd)
    db = d / "db_actions.csv"
    if db.exists():
        a = pd.read_csv(db)
        for v in out["methods"].values():
            v["agent_actions"] = agent_actions(a, v["from"], v["to"])
    return out


def window_metrics(x, evs, usd) -> dict:
    """SLA seconds, p95, worker time / cost, pod and worker changes over the samples x (one method, one window)."""
    inst = x["asg_instances"].fillna(1).copy()
    # The W -> D boundary removal belongs to the harness, not the method: while the ASG still LISTS the terminating
    # W worker at the start of D (instances > desired, ~1 min), count the desired number (final protocol section 5,
    # fixed 2026-11-25 before validation; b without W has no such instance). Later lags are the method's own.
    if "asg_desired" in x and len(x):
        des = x["asg_desired"].astype(float)
        lead = (inst > des).cumprod().astype(bool)          # only the leading run of samples
        inst = inst.where(~lead, des)
    web_workers = (inst - 1).clip(lower=0)
    spec = x["replicas_spec"].ffill()
    acts = {"pod_changes": int((spec.diff().fillna(0) != 0).sum()),
            "pods_max": int(spec.max()), "pods_min": int(spec.min()),
            "worker_changes": int((x["asg_instances"].ffill().diff().fillna(0) != 0).sum()),
            "threshold_scale_events": sum(1 for e in evs if e["event"] == "threshold_scale"
                                          and x["time"].iloc[0] <= e["time"] <= x["time"].iloc[-1])}
    first_worker = x[web_workers > 0]["time"].head(1).tolist()
    return {
        "samples": int(len(x)), "from": x["time"].iloc[0], "to": x["time"].iloc[-1],
        "sla_violation_s": int(15 * (x["p95"] > 0.300).sum()),
        "p95_median_ms": round(1000 * float(x["p95"].median()), 1), "p95_max_ms": round(1000 * float(x["p95"].max()), 1),
        "served_rps_mean": round(float(x["rps"].mean()), 1), "errors_5xx_mean": round(float(x["errors_5xx"].fillna(0).mean()), 3),
        "web_worker_hours": round(float(15 * web_workers.sum() / 3600), 3),
        "web_worker_usd": round(float(15 * web_workers.sum() / 3600 * usd), 4),
        "first_web_worker_sample": first_worker[0] if first_worker else None,
        "actions": acts}


def finish(d, out):
    (d / "pilot_report.json").write_text(json.dumps(out, indent=1, default=str))
    print(f"{'method':8}{'SLA s':>8}{'p95 med':>9}{'p95 max':>9}{'rps':>7}{'worker h':>10}{'USD':>8}{'pods':>8}{'pod chg':>9}{'node chg':>10}")
    rows = [(m, v) for m, v in out["methods"].items()] + [(f"{m}+tail", v["D_tail"]) for m, v in out["methods"].items() if "D_tail" in v]
    for m, v in rows:
        print(f"{m:8}{v['sla_violation_s']:>8}{v['p95_median_ms']:>9}{v['p95_max_ms']:>9}{v['served_rps_mean']:>7}"
              f"{v['web_worker_hours']:>10}{v['web_worker_usd']:>8}{v['actions']['pods_min']:>4}-{v['actions']['pods_max']:<3}"
              f"{v['actions']['pod_changes']:>9}{v['actions']['worker_changes']:>10}")
    return out


if __name__ == "__main__":
    main(sys.argv[1])
