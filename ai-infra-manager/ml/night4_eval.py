"""Night 4: the SINGLE final held-out evaluation (prepared on Day 6 v2, run ONCE after Night 4 finished).

Night 4 replayed 12 unseen compressed days (2026-10-13..24, `experiments/traces/night4_trace.json`).
Nothing here was trained, tuned or chosen on Night 4. Compressed day 0 is warm-up only (seasonal
history); days 1-11 are scored.

  1. forecasting: the FROZEN Night 3 model (ml/models/forecast_night3.pt) + the baselines
     (last value, moving average, linear trend, seasonal naive) on the MEASURED Night 4 request
     rate, with the Night 3 metrics (MAE/RMSE, early warning P/R/lead, flash sales anticipated)
  2. scaling policies in the twin on the Night 4 OFFERED trace: every policy, including the
     ones chosen on validation (rules v2, PPO v2, hybrid, the live pick from
     day6v2_compare_val.json and the SLA-penalty sweep's pick from day6v2_sweep_val.json,
     e.g. hybrid_p1), and the baselines; twin v2 at k = 1.0 and 0.8, twin v1 at k = 1.0
  3. the Day 6 v1 plan (`python -m ml.rl eval night4`: rules / HPA / threshold / AWS-like / PPO v1,
     twin v1) -> day6_rl_eval_night4.json

Before it may run: `RUN=night4 ./experiments/finish_overload.sh` has collected
ml/data/collection_night4.csv. It refuses to run if its result file already exists.

    python -m ml.night4_eval --check    # same code on Night 3 VALIDATION data, nothing written
    python -m ml.night4_eval            # the final evaluation, ONCE
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "experiments" / "results"
OUT = RESULTS / "day6v2_night4.json"
CSV4 = ROOT / "ml" / "data" / "collection_night4.csv"
TRACE4 = ROOT / "experiments" / "traces" / "night4_trace.json"
SCORED_DAYS = range(1, 12)


def forecasting(check: bool) -> dict:
    from ml import forecast_night3 as fn
    if not check:                      # point the Night 3 code at the Night 4 data
        fn.CSV, fn.TRACE = CSV4, TRACE4
        fn.SPLIT_DAYS["night4"] = SCORED_DAYS
    split = "val" if check else "night4"
    df = fn.load()
    net, meta = fn.load_model()
    name = json.loads(fn.SELECT_JSON.read_text())["chosen"]["model"]
    res = fn.evaluate(df, split, {name: lambda x, s: fn.predict(net, meta, x, s)})
    fn.show("CHECK (Night 3 val)" if check else "NIGHT 4 (held-out)", res)
    return {"model": name, "rows": int(len(df)), "served_vs_offered": fn.served_vs_offered(df), "result": res}


def policies(check: bool) -> dict:
    from ml import rl, rl2
    tr = rl2.twin_v2()
    eps = rl.episodes("val") if check else rl.episodes("night4", night4=True)
    conds = {"twin_v2_k1.0": (1.0, tr), "twin_v2_k0.8": (0.8, tr), "twin_v1_k1.0": (1.0, None)}
    res = rl2.table(eps, conds)
    sel = RESULTS / "day6v2_compare_val.json"
    chosen = json.loads(sel.read_text())["selection"] if sel.exists() else None
    sw = RESULTS / "day6v2_sweep_val.json"
    sweep = json.loads(sw.read_text())["selection"] if sw.exists() else None
    winner = rl2.sweep_winner()
    return {"episodes": [e["name"] for e in eps], "conditions": {k: {"k": v[0], "twin": "v2" if v[1] else "v1"}
                                                                 for k, v in conds.items()},
            "chosen_on_validation": chosen, "chosen_on_validation_sweep": sweep,
            "sweep_model": str(winner[1].name) if winner else None, "results": res}


def main() -> None:
    sys.path.insert(0, str(ROOT))
    check = "--check" in sys.argv
    if not check:
        if OUT.exists():
            sys.exit(f"{OUT.name} exists: the Night 4 held-out evaluation was already run once")
        if not CSV4.exists():
            sys.exit(f"{CSV4} is missing: finish and collect Night 4 first (RUN=night4 ./experiments/finish_overload.sh)")
    out = {"started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "check": check,
           "forecasting": forecasting(check), "policies": policies(check)}
    if check:
        print("check passed (Night 3 validation data; nothing written)")
        return
    from ml import rl
    v1 = rl.evaluate("night4")
    (RESULTS / "day6_rl_eval_night4.json").write_text(json.dumps(v1, indent=1, default=float))
    out["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    OUT.write_text(json.dumps(out, indent=1, default=float))
    print("written", OUT.name, "and day6_rl_eval_night4.json")


if __name__ == "__main__":
    main()
