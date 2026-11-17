"""Anomaly detection: Isolation Forest trained on NORMAL periods only, vs a threshold baseline.

Data (exported read-only from Prometheus at 15 s by `python -m ml.anomaly export`, the same
QUERIES as the collection CSVs plus login_fail_rate and error_5xx_rate):
  night1       normal (training)                    2026-11-14 18:59 - 11-15 08:35 (pause excluded)
  faults_day3  Day 3 fault tests (fault_log.csv)    2026-11-15 08:36 - 10:48
  overload1    overload without a fault              2026-11-15 12:45 - 15:15
  night2       normal (training before 22:00, held-out after) + overload segments (no fault)
  day4         Day 4 live: scenario a (overload, no fault) and faults b, b2, c, d, e, f
  a2           2026-11-18 re-run of scenario a (overload, no fault)

Features per sample (all from the metrics the agents already read):
  p95_latency (s, clipped at 5), cpu_util (x request), cpu_per_req (cores per req/s),
  mem_per_pod (fraction of the 256 MiB limit), unavailable (share of desired pods not available),
  restarts_2m (container restarts in the last 2 min), login_fail_rate (/s), error_5xx_rate (/s)

Threshold: an anomaly score above the 99.5th percentile of the TRAINING normal scores.
Baseline: the monitoring thresholds (p95 > 300 ms, any pod unavailable, any restart in 2 min,
login failures >= 0.5/s, memory >= 80 % of the limit, 5xx >= 1/s).

    python -m ml.anomaly export     # Prometheus -> ml/data/anomaly_<period>.csv (read-only)
    python -m ml.anomaly train      # fit, evaluate, save ml/models/anomaly_iforest.joblib + .json
    python -m ml.anomaly score      # live score of the latest sample (read-only)
"""
import csv
import json
import sys
from datetime import datetime, timedelta, timezone

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

from ml import dataset

ROOT = dataset.ROOT
MODEL = ROOT / "ml" / "models" / "anomaly_iforest.joblib"
META = ROOT / "ml" / "models" / "anomaly_iforest.json"
RESULTS_JSON = ROOT / "experiments" / "results" / "day5_anomaly.json"
EXTRA = {"login_fail_rate": 'sum(rate(login_failures_total{namespace="demo"}[1m]))',
         "error_5xx_rate": 'sum(rate(http_requests_total{namespace="demo",status=~"5..|5xx"}[1m]))'}
PERIODS = {
    "night1": ("2026-11-14T18:59:00Z", "2026-11-15T08:35:30Z", [("2026-11-14T19:12:22Z", "2026-11-14T19:21:17Z")]),
    "faults_day3": ("2026-11-15T08:36:00Z", "2026-11-15T10:48:00Z", []),
    "overload1": ("2026-11-15T12:45:00Z", "2026-11-15T15:15:00Z", []),
    "night2": ("2026-11-15T17:24:42Z", "2026-11-16T04:24:42Z", []),
    "day4": ("2026-11-17T15:40:00Z", "2026-11-17T18:02:00Z", []),
    "a2": ("2026-11-17T20:25:00Z", "2026-11-17T20:52:00Z", []),
}
FEATURES = ["p95_latency", "cpu_util", "cpu_per_req", "mem_per_pod", "unavailable", "restarts_2m",
            "login_fail_rate", "error_5xx_rate"]
# Day 4 live fault windows: fault start -> end of that scenario's loop (day4_events.csv)
DAY4_FAULTS = [("b broken-deploy", "2026-11-17T16:40:52Z", "2026-11-17T16:45:40Z"),
               ("b2 broken-deploy", "2026-11-17T16:49:24Z", "2026-11-17T16:55:33Z"),
               ("c memory-leak", "2026-11-17T16:58:02Z", "2026-11-17T17:01:21Z"),
               ("d fill-disk", "2026-11-17T17:02:57Z", "2026-11-17T17:07:31Z"),
               ("e stop-node", "2026-11-17T17:14:08Z", "2026-11-17T17:19:56Z"),
               ("f brute-force", "2026-11-17T17:22:14Z", "2026-11-17T17:25:00Z")]
# overload without a fault (Day 4 a ramp until the load dropped; a2 ramp)
NO_FAULT_OVERLOAD = [("2026-11-17T15:52:28Z", "2026-11-17T16:19:52Z"), ("2026-11-17T20:25:30Z", "2026-11-17T20:45:00Z")]


def export():
    from core.metrics import QUERIES, export_range
    when = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
    queries = {**QUERIES, **EXTRA}
    import core.metrics as m
    saved = m.QUERIES
    try:
        m.QUERIES = queries                                  # export_range reads core.metrics.QUERIES
        for name, (a, b, excl) in PERIODS.items():
            path = dataset.DATA / f"anomaly_{name}.csv"
            export_range(when(a), when(b), 15, path, [(when(x), when(y)) for x, y in excl])
            print(f"wrote {path} ({sum(1 for _ in open(path)) - 1} rows)")
    finally:
        m.QUERIES = saved


def fault_windows():
    out = []
    for r in csv.DictReader(open(dataset.RESULTS / "fault_log.csv")):
        out.append((f"day3 {r['fault']} {r['start_utc'][11:16]}", r["start_utc"], r["end_utc"] or r["reset_utc"]))
    return out + DAY4_FAULTS


def features(df: pd.DataFrame) -> pd.DataFrame:
    f = pd.DataFrame(index=df.index)
    rps = df["request_rate"].fillna(0)
    reps = df["replicas"].fillna(df["replicas_spec"]).fillna(1)
    spec = df["replicas_spec"].fillna(reps)
    f["p95_latency"] = df["p95_latency"].fillna(0).clip(upper=5)
    f["cpu_util"] = df["cpu_util"].fillna(0)
    f["cpu_per_req"] = df["cpu_cores"].fillna(0) / rps.clip(lower=1)
    f["mem_per_pod"] = df["memory_bytes"].fillna(0) / reps.clip(lower=1) / (256 * 2 ** 20)
    f["unavailable"] = ((spec - reps).clip(lower=0) / spec.clip(lower=1))
    f["restarts_2m"] = df.groupby("block")["restarts"].transform(lambda s: s.ffill().diff(8)).fillna(0).clip(lower=0)
    f["login_fail_rate"] = df["login_fail_rate"].fillna(0)
    f["error_5xx_rate"] = df["error_5xx_rate"].fillna(0)
    return f[FEATURES]


def load():
    frames = []
    for name in PERIODS:
        d = pd.read_csv(dataset.DATA / f"anomaly_{name}.csv")
        d["period_name"] = name
        d["block"] = name + "-" + (d["timestamp"].diff().fillna(15) > 16).cumsum().astype(str)
        frames.append(d)
    df = pd.concat(frames, ignore_index=True)
    # labels
    t = df["timestamp"].to_numpy()
    df["fault"] = ""
    for label, a, b in fault_windows():
        df.loc[(t >= dataset.ts(a)) & (t <= dataset.ts(b)), "fault"] = label
    night2 = dataset.load_run("night2")[["timestamp", "period"]]
    df = df.merge(night2.rename(columns={"period": "n2_period"}), on="timestamp", how="left")
    t = df["timestamp"].to_numpy()
    over = (df["period_name"] == "overload1") | (df["n2_period"] == "overload_spike")
    for a, b in NO_FAULT_OVERLOAD:
        over |= (t >= dataset.ts(a)) & (t <= dataset.ts(b))
    df["overload_no_fault"] = over & (df["fault"] == "")
    n2_normal = (df["period_name"] == "night2") & (df["n2_period"] == "normal")
    cut = dataset.ts("2026-11-15T22:00:00Z")
    df["role"] = "other"
    df.loc[(df["period_name"] == "night1") | (n2_normal & (t < cut)), "role"] = "train_normal"
    df.loc[n2_normal & (t >= cut), "role"] = "heldout_normal"
    df.loc[df["overload_no_fault"], "role"] = "overload_no_fault"
    df.loc[df["fault"] != "", "role"] = "fault"
    return df


def threshold_rules(f: pd.DataFrame) -> pd.Series:
    return ((f["p95_latency"] > 0.3) | (f["unavailable"] > 0) | (f["restarts_2m"] > 0)
            | (f["login_fail_rate"] >= 0.5) | (f["mem_per_pod"] >= 0.8) | (f["error_5xx_rate"] >= 1.0))


def evaluate(flags: np.ndarray, df: pd.DataFrame) -> dict:
    role = df["role"].to_numpy()
    ev = role != "train_normal"
    fault = role == "fault"
    tp, fp = int((flags & fault & ev).sum()), int((flags & ~fault & ev).sum())
    per_fault, delays = [], []
    t = df["timestamp"].to_numpy()
    for label, a, b in fault_windows():
        m = (t >= dataset.ts(a)) & (t <= dataset.ts(b))
        hit = np.where(m & flags)[0]
        d = float(t[hit[0]] - dataset.ts(a)) if len(hit) else None
        per_fault.append({"fault": label, "samples": int(m.sum()), "flagged": int((m & flags).sum()),
                          "detected": bool(len(hit)), "delay_s": d})
        if d is not None:
            delays.append(d)
    def rate(mask):
        return {"samples": int(mask.sum()), "flagged": int((flags & mask).sum()),
                "rate": round(float((flags & mask).sum() / mask.sum()), 4) if mask.sum() else None}
    return {"sample_precision": round(tp / (tp + fp), 3) if tp + fp else None,
            "sample_recall": round(tp / fault.sum(), 3) if fault.sum() else None,
            "faults_detected": sum(p["detected"] for p in per_fault), "faults": len(per_fault),
            "mean_delay_s": round(float(np.mean(delays)), 1) if delays else None,
            "median_delay_s": round(float(np.median(delays)), 1) if delays else None,
            "fp_rate_heldout_normal": rate(role == "heldout_normal"),
            "fp_rate_overload_no_fault": rate(role == "overload_no_fault"),
            "per_fault": per_fault}


# v2 (designed AFTER seeing v1's evaluation): Isolation Forest only on the features that vary in
# normal operation, plus a range check learned from the clean training data. In training,
# restarts_2m and error_5xx_rate are always 0 and unavailable almost always 0: a forest cannot
# split on a constant, so v1 never treated restarts as unusual.
CONTINUOUS = ["p95_latency", "cpu_util", "cpu_per_req", "mem_per_pod", "login_fail_rate"]


def range_flags(f: pd.DataFrame, upper: dict) -> pd.Series:
    """Any feature above the highest value seen in the clean training data."""
    return pd.concat([f[k] > upper[k] for k in FEATURES], axis=1).any(axis=1)


def fit_v2(f_train: pd.DataFrame):
    model = IsolationForest(n_estimators=300, random_state=0).fit(f_train[CONTINUOUS])
    s = -model.score_samples(f_train[CONTINUOUS])
    return model, float(np.percentile(s, 99.5)), {k: float(f_train[k].max()) for k in FEATURES}


def flags_v2(model, thr, upper, f):
    return (-model.score_samples(f[CONTINUOUS]) > thr) | range_flags(f, upper).to_numpy()


def train():
    df = load()
    f = features(df)
    tr = (df["role"] == "train_normal").to_numpy()
    v1 = IsolationForest(n_estimators=300, random_state=0).fit(f[tr])
    s1 = -v1.score_samples(f)                                    # higher = more anomalous
    thr1 = float(np.percentile(s1[tr], 99.5))
    model, thr, upper = fit_v2(f[tr])
    flags = {"isolation_forest_v1_all_features": s1 > thr1,
             "isolation_forest_v2_plus_range": flags_v2(model, thr, upper, f),
             "isolation_forest_v2_forest_part_only": -model.score_samples(f[CONTINUOUS]) > thr,
             "range_check_only": range_flags(f, upper).to_numpy(),
             "threshold_baseline": threshold_rules(f).to_numpy()}
    res = {"rows": {r: int((df["role"] == r).sum()) for r in df["role"].unique()},
           "threshold_score_v1": round(thr1, 4), "threshold_score_v2": round(thr, 4),
           "train_max": {k: round(v, 4) for k, v in upper.items()}}
    no_over = (df["role"] != "overload_no_fault").to_numpy()
    for name, fl in flags.items():
        r = evaluate(np.asarray(fl), df)
        fault = (df["role"] == "fault").to_numpy() & no_over
        ev = (df["role"] != "train_normal").to_numpy() & no_over
        tp, fp = int((fl & fault).sum()), int((fl & ~fault & ev).sum())
        r["sample_precision_without_overload_rows"] = round(tp / (tp + fp), 3) if tp + fp else None
        res[name] = r
    mu, sd = f[tr].mean(), f[tr].std().replace(0, 1e-9)
    meta = {"version": "v2: IsolationForest on CONTINUOUS + range check", "features": FEATURES,
            "continuous": CONTINUOUS, "threshold_score": thr, "train_max": upper, "train_rows": int(tr.sum()),
            "train": "night1 + night2 normal segments before 22:00 (no faults)",
            "train_mean": mu.round(6).to_dict(), "train_std": sd.round(6).to_dict(),
            "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    MODEL.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, MODEL)
    META.write_text(json.dumps(meta, indent=1))
    RESULTS_JSON.write_text(json.dumps(res, indent=1))
    for name in flags:
        r = res[name]
        print(f"{name:38s} P {r['sample_precision']} (no-overload P {r['sample_precision_without_overload_rows']}) "
              f"R {r['sample_recall']} faults {r['faults_detected']}/{r['faults']} delay {r['mean_delay_s']} s | "
              f"FP normal {r['fp_rate_heldout_normal']['rate']} FP overload {r['fp_rate_overload_no_fault']['rate']}")
    print(f"wrote {RESULTS_JSON}")
    return res


def score(now: datetime | None = None) -> dict:
    """Live: last 3 minutes from Prometheus (read-only), score the latest sample."""
    from core.metrics import QUERIES, _query_range
    model, meta = joblib.load(MODEL), json.loads(META.read_text())
    end = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    start = end - timedelta(minutes=3)
    cols = {k: _query_range(q, start, end, 15) for k, q in {**QUERIES, **EXTRA}.items()}
    stamps = sorted(set().union(*cols.values()))
    if not stamps:
        return {"score": None, "anomalous": None, "why": "no data"}
    df = pd.DataFrame([{k: cols[k].get(t) for k in cols} | {"timestamp": t} for t in stamps])
    df["block"] = "live"
    f = features(df).astype(float)
    last = f.iloc[[-1]]
    s = float(-model.score_samples(last[meta["continuous"]])[0])
    above = [k for k in FEATURES if last.iloc[0][k] > meta["train_max"][k]]
    z = ((last.iloc[0] - pd.Series(meta["train_mean"])) / pd.Series(meta["train_std"])).abs()
    top = list(dict.fromkeys(above + [k for k in z.sort_values(ascending=False).index[:3] if z[k] > 3]))
    return {"score": round(s, 4), "threshold": round(meta["threshold_score"], 4),
            "anomalous": bool(s > meta["threshold_score"] or above), "above_training_range": above,
            "at": datetime.fromtimestamp(stamps[-1], timezone.utc).isoformat(),
            "unusual_features": {k: round(float(last.iloc[0][k]), 4) for k in top},
            "features": {k: round(float(v), 4) for k, v in last.iloc[0].items()}}


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "train"
    if cmd == "export":
        export()
    elif cmd == "score":
        print(json.dumps(score(), indent=1))
    else:
        train()
