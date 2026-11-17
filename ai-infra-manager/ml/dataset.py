"""Training data for the Day 5 models: the three collection runs, labelled per 15 s sample.

Runs (chronological):
  night1     2026-11-14 18:59 - 11-15 08:35  mixed_night (normal, peak 60 users), cycler 2-6 pods,
             one node. Pause 19:12-19:21 already excluded from the CSV. OLD probes (liveness and
             readiness 1 s timeout, liveness 3 x 10 s).
  overload1  2026-11-15 12:45 - 15:15        mixed_overload (every segment above capacity, peaks
             1.5 x the server), web pinned to the server. OLD probes: 58 liveness restarts.
  night2     2026-11-15 17:24 - 11-16 04:24  mixed_night2, 60/40 normal/overload, web pinned to
             the server. Liveness 5 s x 6 (no restarts), readiness still 1 s (0 ready pods during
             spikes for 960 s in total).

Labels from the Locust segment lines: `period` = "overload_spike" if the segment kind is
overload or its shape is spike/spikes, else "normal". `saturated` = server CPU >= 0.95 or
p95 > 300 ms: there the measured request rate is SERVED load (closed-loop Locust users wait for
each answer, so a slow server is sent fewer requests), not the load users would have sent.

Splits (chronological, no overlap; windows never cross a split or a gap):
  train  night1 + overload1 + night2 before 20:00
  val    night2 20:00 - 22:00   (overload "spikes" 20:20, overload ramp 21:12)
  test   night2 22:00 - 04:24   (overload spikes 22:01, 22:46, 23:30; overload waves, plateau, ramps)
"""
import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA, RESULTS = ROOT / "ml" / "data", ROOT / "experiments" / "results"
STEP = 15
RUNS = {
    "night1": {"probes": "old: liveness 1 s x3, readiness 1 s"},
    "overload1": {"probes": "old: liveness 1 s x3, readiness 1 s"},
    "night2": {"probes": "liveness 5 s x6, readiness 1 s"},
}
SPLITS = {"val": ("2026-11-15T20:00:00Z", "2026-11-15T22:00:00Z"),
          "test": ("2026-11-15T22:00:00Z", "2026-11-16T04:24:43Z")}
# Measured max req/s within the 300 ms SLA (capacity.csv, overload1); 4+ pods = server saturated.
CAPACITY_RPS = {1: 44.84, 2: 105.89, 3: 157.27, 4: 225.79}


def ts(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def capacity_rps(replicas) -> float:
    r = int(max(1, min(4, round(replicas)))) if replicas == replicas else 1
    return CAPACITY_RPS[r]


def segments(run: str) -> list[dict]:
    out = []
    for line in open(RESULTS / f"locust_{run}.log"):
        if '"event": "segment"' in line:
            s = json.loads(line[line.index("{"):])
            s["t"] = ts(s["time"])
            s.setdefault("kind", "overload" if run == "overload1" else "normal")
            out.append(s)
    return sorted(out, key=lambda s: s["t"])


def load_run(run: str) -> pd.DataFrame:
    df = pd.read_csv(DATA / f"collection_{run}.csv")
    df["run"] = run
    segs = segments(run)
    starts = np.array([s["t"] for s in segs])
    idx = np.searchsorted(starts, df["timestamp"].to_numpy(), side="right") - 1
    df["kind"] = [segs[i]["kind"] if i >= 0 else "normal" for i in idx]
    df["shape"] = [segs[i]["shape"] if i >= 0 else "steady" for i in idx]
    df["period"] = np.where((df["kind"] == "overload") | df["shape"].isin(["spike", "spikes"]),
                            "overload_spike", "normal")
    df["saturated"] = (df["node_cpu_busy"] >= 0.95) | (df["p95_latency"] > 0.3)
    # contiguous blocks: a new block after any gap > 1 step (e.g. night1's excluded pause)
    df["block"] = (df["timestamp"].diff().fillna(STEP) > STEP + 1).cumsum()
    return df


def load_all() -> pd.DataFrame:
    df = pd.concat([load_run(r) for r in RUNS], ignore_index=True)
    df["block"] = df["run"] + "-" + df["block"].astype(str)
    df["split"] = "train"
    for name, (a, b) in SPLITS.items():
        df.loc[(df["run"] == "night2") & (df["timestamp"] >= ts(a)) & (df["timestamp"] < ts(b)), "split"] = name
    num = df.select_dtypes("number").columns
    df[num] = df.groupby("block")[num].transform(lambda s: s.ffill().bfill())   # rare empty cells
    return df


def windows(df: pd.DataFrame, split: str, n_in: int, n_out: int, stride: int = 1):
    """(block, start index) pairs whose n_in + n_out rows lie in one block and one split."""
    out = []
    for _, g in df[df["split"] == split].groupby(["block"], sort=False):
        idx = g.index.to_numpy()
        # rows of one block in one split are consecutive in df
        for k in range(0, len(idx) - n_in - n_out + 1, stride):
            out.append(idx[k])
    return np.array(out, dtype=int)


if __name__ == "__main__":
    df = load_all()
    print(df.groupby(["split", "run"]).agg(rows=("timestamp", "size"),
                                          start=("time_utc", "min"), end=("time_utc", "max")))
    print(df.groupby(["split", "period"]).size().unstack(fill_value=0))
    print("saturated share by split:", df.groupby("split")["saturated"].mean().round(3).to_dict())
