"""Forecaster parity on the Day 7 live test (read-only; no cluster, no AWS).

    python -m ml.forecast_parity               -> experiments/results/forecast_parity_day7.json
    python -m ml.forecast_parity attribution   -> experiments/results/forecast_parity_attribution.json

Replays the measured Day 7 demand (experiments/results/day7_metrics.csv, the Prometheus export of the same
queries the live forecaster reads) through
  A. the OFFLINE evaluation path: forecast_night3.load-style frame (row i = step i from TRACE_START, position
     (i % 240) / 240) + windows() + predict(), exactly as night4_eval / select / test do
  B. the LIVE path: forecast_night3.predict_live(now, fetch=<the same rows as Prometheus would return>) with
     forecast_day_origin_epoch = TRACE_START, forecast_day_seconds = 3600, as the Day 7 loop ran
and compares, at every measured origin, the model inputs (x: 120 x 6 features, seas: 40 values) and outputs.
Then C: what the loop really recorded live (day7_passes.jsonl: rps_now, rps_peak per pass) vs B at the same time.
Then the error: MAE of the 40-step forecast on Day 7 vs Night 4 offline (8.95), and two counterfactuals for the
8 -> 3 pod hand-off (cpu_cores / node_cpu_busy as Night 4's 8-pod setup would have shown for the same req/s).
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from core.config import settings
from ml import forecast_night3 as f3

ROOT = f3.ROOT
R = ROOT / "experiments" / "results"
TRACE_START = 1795117182
MEAS0, MEAS1 = TRACE_START + 3600 + 378, TRACE_START + 4 * 3600      # 20:46:00Z .. 23:39:42Z


def offline_frame(csv: Path, start: float) -> pd.DataFrame:
    """forecast_night3.load() for any export whose row 0 is a trace start (15-s grid)."""
    df = pd.read_csv(csv).sort_values("timestamp").reset_index(drop=True)
    df = df[df["timestamp"] >= start].reset_index(drop=True)
    num = df.select_dtypes("number").columns
    df[num] = df[num].ffill().bfill()
    df["p95_latency"] = df["p95_latency"].clip(upper=2.0)
    df["step"] = np.arange(len(df))
    pos = (df["step"] % f3.DAY) / f3.DAY
    df["sin"], df["cos"] = np.sin(2 * np.pi * pos), np.cos(2 * np.pi * pos)
    return df


def live_path(df_raw: pd.DataFrame, t_epoch: float, predict_fn_capture: dict, model_loader):
    """predict_live with a fake Prometheus fetch that returns the recorded rows up to `end`."""
    def fetch(end, steps):
        e = end.timestamp()
        rows = df_raw[(df_raw["timestamp"] <= e) & (df_raw["timestamp"] > e - 15 * steps)]
        return rows[["timestamp"] + f3.BASE].reset_index(drop=True)
    return f3.predict_live(datetime.fromtimestamp(t_epoch, timezone.utc), fetch=fetch, model="lstm_night3",
                           loader=model_loader)


def main():
    net, meta = f3.load_model()
    settings.forecast_day_origin_epoch, settings.forecast_day_seconds = float(TRACE_START), 3600
    raw = pd.read_csv(R / "day7_metrics.csv").sort_values("timestamp").reset_index(drop=True)
    off = offline_frame(R / "day7_metrics.csv", TRACE_START)
    assert (np.diff(off["timestamp"]) == 15).all(), "export is not a regular 15-s grid"
    ts = np.array([i for i in range(len(off)) if MEAS0 <= off["timestamp"][i] and i + f3.N_OUT < len(off)
                   and i >= f3.DAY + f3.N_OUT])
    x_off, y_off, s_off = f3.windows(off, ts)
    p_off = f3.predict(net, meta, x_off, s_off)

    # B. live path, capturing the exact model inputs
    cap = {}
    orig_predict = f3.predict

    def capturing(n, m, x, s):
        cap.setdefault("x", []).append(x.copy())
        cap.setdefault("s", []).append(s.copy())
        return orig_predict(n, m, x, s)
    f3.predict = capturing
    live = []
    try:
        for i in ts:
            cap.clear()
            r = live_path(raw, float(off["timestamp"][i]), cap, lambda: (net, meta))
            # predict_live calls predict twice (forecast, then the 10-min-ago backtest): the first is the forecast
            live.append({"x": cap["x"][0][0], "s": cap["s"][0][0], "pred": np.array(r["rps"]),
                         "trusted": r.get("trusted"), "error_ratio": r.get("error_ratio")})
    finally:
        f3.predict = orig_predict
    x_live = np.stack([d["x"] for d in live])
    s_live = np.stack([d["s"] for d in live])
    p_live = np.stack([d["pred"] for d in live])

    out = {"origins": int(len(ts)), "window_utc": [datetime.fromtimestamp(MEAS0, timezone.utc).isoformat(),
                                                    datetime.fromtimestamp(MEAS1, timezone.utc).isoformat()]}
    feat_diff = np.abs(x_live - x_off).max(axis=(0, 1))
    out["A_vs_B"] = {"x_max_abs_diff_per_feature": dict(zip(f3.FEATS, [round(float(v), 6) for v in feat_diff])),
                     "seas_max_abs_diff": round(float(np.abs(s_live - s_off).max()), 6),
                     "pred_max_abs_diff": round(float(np.abs(p_live - p_off).max()), 4)}

    # C. what the loop really saw live vs the replay at the same instant
    passes = [json.loads(line) for line in open(R / "day7_passes.jsonl")]
    rec = []
    for p in passes:
        fc = ((p["summary"].get("monitoring") or {}).get("forecast")) or {}
        if not fc.get("usable") or not fc.get("made_at"):
            continue
        t = datetime.fromisoformat(fc["made_at"]).timestamp()
        if not (MEAS0 <= t <= MEAS1 - 600):
            continue
        r = live_path(raw, t, {}, lambda: (net, meta))
        rec.append({"made_at": fc["made_at"], "live_rps_now": fc["rps_now"], "replay_rps_now": r["rps_now"],
                    "live_peak": fc["rps_peak"], "replay_peak": r["rps_peak"],
                    "live_peak_in_s": fc["peak_in_s"], "replay_peak_in_s": r["peak_in_s"],
                    "history_points": fc.get("history_points"), "replay_history_points": r.get("history_points")})
    rd = pd.DataFrame(rec)
    out["C_live_recorded_vs_replay"] = {
        "passes": int(len(rd)),
        "rps_now_mae": round(float((rd["live_rps_now"] - rd["replay_rps_now"]).abs().mean()), 3),
        "rps_now_max_abs": round(float((rd["live_rps_now"] - rd["replay_rps_now"]).abs().max()), 3),
        "peak_mae": round(float((rd["live_peak"] - rd["replay_peak"]).abs().mean()), 3),
        "peak_max_abs": round(float((rd["live_peak"] - rd["replay_peak"]).abs().max()), 3),
        "peak_in_s_equal_share": round(float((rd["live_peak_in_s"] == rd["replay_peak_in_s"]).mean()), 3),
        "history_points_live": sorted(set(int(v) for v in rd["history_points"].dropna()))[:5]}

    # error of the forecast itself: Day 7 vs Night 4 offline (same model, same metric)
    def mae(p, y):
        e = np.abs(p - y)
        return {"mae": round(float(e.mean()), 2), "mae_at_10min": round(float(e[:, -1].mean()), 2)}
    out["error_day7_offline_path"] = mae(p_off, y_off)
    out["error_day7_seasonal_naive"] = mae(s_off, y_off)
    out["error_night4_offline_reference"] = {"lstm_tod_seasonal": 8.95, "seasonal_naive": 10.36,
                                             "source": "experiments/results/day6v2_night4.json"}
    # per day (the first measured day starts right after the 8 -> 3 hand-off)
    day_of = ((off["timestamp"][ts].to_numpy() - TRACE_START) // 3600).astype(int)
    out["error_by_day"] = {f"day{d}": {**mae(p_off[day_of == d], y_off[day_of == d]),
                                       "seasonal_naive": mae(s_off[day_of == d], y_off[day_of == d])["mae"]}
                           for d in sorted(set(day_of))}
    # how different are the days themselves? (yesterday at the same time vs today, the seasonal input)
    out["day_to_day_change_mean_abs"] = round(float(np.abs(y_off - s_off).mean()), 2)

    # counterfactual for the 8 -> 3 hand-off: cpu_cores / node_cpu_busy as Night 4's fixed 8-pod setup shows them
    n4 = offline_frame(ROOT / "ml" / "data" / "collection_night4.csv", 0)
    fits = {c: np.polyfit(n4["request_rate"], n4[c], 1) for c in ("cpu_cores", "node_cpu_busy", "p95_latency")}
    cf = off.copy()
    for c, (a, b) in fits.items():
        cf[c] = a * cf["request_rate"] + b
    x_cf, _, s_cf = f3.windows(cf, ts)
    out["counterfactual_8pod_features"] = {
        **mae(f3.predict(net, meta, x_cf, s_cf), y_off),
        "how": "cpu_cores, node_cpu_busy, p95 replaced by Night 4's linear fit on request_rate (8 pods spread)"}
    rr_only = off.copy()
    for c in ("cpu_cores", "node_cpu_busy", "p95_latency"):
        rr_only[c] = float(n4[c].mean())
    x_rr, _, s_rr = f3.windows(rr_only, ts)
    out["counterfactual_constant_side_features"] = mae(f3.predict(net, meta, x_rr, s_rr), y_off)
    # feature shift itself: Day 7 measured vs Night 4 at the same request rate
    shift = {}
    for c in ("cpu_cores", "node_cpu_busy", "p95_latency"):
        a, b = fits[c]
        resid = off[c][ts] - (a * off["request_rate"][ts] + b)
        shift[c] = {"day7_mean": round(float(off[c][ts].mean()), 3),
                    "night4_fit_at_day7_rps_mean": round(float((a * off["request_rate"][ts] + b).mean()), 3),
                    "mean_residual": round(float(resid.mean()), 3)}
    out["feature_shift_vs_night4_8pods"] = shift
    # served vs offered (Locust target lines)
    tgt = []
    for line in open(R / "locust_day7.log"):
        if '"target"' in line or '"event": "target"' in line:
            try:
                e = json.loads(line[line.index("{"):])
                tgt.append((e.get("time") or e.get("ts"), e.get("target_rps") or e.get("rps") or e.get("users")))
            except (ValueError, KeyError):
                pass
    out["locust_target_lines"] = len(tgt)
    (R / "forecast_parity_day7.json").write_text(json.dumps(out, indent=1, default=str))
    print(json.dumps(out, indent=1, default=str))


def attribution():
    """Same trace days, two runs: Night 4 (8 pods spread, no agent) vs Day 7 (agent: 3-8 pods, server-only at
    times). Swap Day 7's columns into the Night 4 frame one at a time to see which input moves the LSTM error.
    -> experiments/results/forecast_parity_attribution.json"""
    net, meta = f3.load_model()
    d7 = offline_frame(R / "day7_metrics.csv", TRACE_START)
    n4 = offline_frame(ROOT / "ml" / "data" / "collection_night4.csv", 0)
    off = 8 * f3.DAY                                   # Day 7 trace step 0 = Night 4 day 8

    def run(frame, ts):
        x, y, s = f3.windows(frame, ts)
        p = f3.predict(net, meta, x, s)
        return {"lstm_mae": round(float(np.abs(p - y).mean()), 2), "seasonal_naive_mae": round(float(np.abs(s - y).mean()), 2)}
    ts7 = np.arange(f3.DAY + 26, 4 * f3.DAY - f3.N_OUT)         # measured days 1-3 (20:46:00Z ..)
    out = {"same_days_night4_run": run(n4, ts7 + off), "same_days_day7_run": run(d7, ts7)}
    rr7 = d7["request_rate"].to_numpy()[f3.DAY:4 * f3.DAY - f3.N_OUT]
    rr4 = n4["request_rate"].to_numpy()[off + f3.DAY:off + 4 * f3.DAY - f3.N_OUT]
    out["served_request_rate_day7_vs_night4_mae"] = round(float(np.abs(rr7 - rr4).mean()), 2)
    for cols in (["request_rate"], ["cpu_cores"], ["node_cpu_busy"], ["p95_latency"],
                 ["cpu_cores", "node_cpu_busy", "p95_latency"]):
        h = n4.iloc[off:off + 4 * f3.DAY].reset_index(drop=True).copy()
        for c in cols:
            h[c] = d7[c].to_numpy()[:4 * f3.DAY]
        out["night4_run_with_day7_" + "+".join(cols)] = run(h, ts7)
    (R / "forecast_parity_attribution.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    import sys
    attribution() if sys.argv[1:] == ["attribution"] else main()
