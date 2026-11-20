"""Day 7 live autonomous test: measured numbers from the collected files (no cluster access).

    python -m experiments.day7_report            -> prints JSON, writes results/day7_live_numbers.json

Inputs (experiments/results/): day7_state.env, day7_events.csv, day7_metrics.csv (Prometheus, 15 s),
day7_passes.jsonl (loop passes), day7_actions.json (audit rows), day7_asg_activities.json,
locust_day7.log; the schedule traces/day7_trace.json.

Definitions
- Measured window: first autonomous loop pass -> TRACE_START + 4 h (end of compressed day 3).
- SLA-violation time: 15-s Prometheus samples with p95 > 300 ms, x 15 s (the loop's own 30-s view is
  reported too).
- Worker cost: instance hours from the ASG activity history (launch start -> termination end), x the
  Pricing API cache (.cache/prices.json): c7i-flex.large + public IPv4 + 20 GB gp3. Web worker(s) and
  the load generator are reported separately; only web workers depend on the agent.
- Proactive scale-up: the pass flagged it (rules v2 WITHOUT the forecast would not have acted).
  Lead time (estimate): the same rules v2, without the forecast, replayed on the measured demand of
  the following passes with the cluster held at the pre-action size; lead = time until they would
  first have taken the same action (> 15 min = "not within 15 min").
- Node timing: scale_nodes +1 action -> ASG launch start / InService -> first pass with one more
  Ready web worker (pass resolution ~30 s); -1: action duration from the audit row.
"""
import csv
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agents.policy_v2 import load_rules_params
from agents.rules_v2 import RulesV2

HERE = Path(__file__).parent
R = HERE / "results"
ROOT = HERE.parent
SLA = 0.300
DAY_S = 3600


def ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def utc(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M:%S")


def load_state() -> dict:
    out = {}
    for line in (R / "day7_state.env").read_text().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def price_per_hour() -> dict:
    p = json.loads((ROOT / ".cache" / "prices.json").read_text())
    worker = p["ec2_hourly"]["c7i-flex.large"] + p["public_ipv4_hourly"] + 20 * p["gp3_gb_month"] / 730
    return {"worker_usd_per_hour": round(worker, 5), "fetched_at": p["fetched_at"]}


def metrics(t0: float, t1: float) -> dict:
    rows = [r for r in csv.DictReader(open(R / "day7_metrics.csv")) if t0 <= float(r["timestamp"]) <= t1]
    p95 = [(float(r["timestamp"]), float(r["p95_latency"])) for r in rows if r["p95_latency"]]
    rps = [float(r["request_rate"]) for r in rows if r["request_rate"]]
    over = [t for t, v in p95 if v > SLA]
    return {"samples": len(rows), "p95_samples": len(p95), "sla_violation_s": 15 * len(over),
            "p95_max_ms": round(max(v for _, v in p95) * 1000) if p95 else None,
            "p95_median_ms": round(sorted(v for _, v in p95)[len(p95) // 2] * 1000) if p95 else None,
            "served_rps_mean": round(sum(rps) / len(rps), 1) if rps else None,
            "served_rps_max": round(max(rps), 1) if rps else None,
            "violation_times": [utc(t) for t in over]}


def offered(trace: dict, start: float, t0: float, t1: float) -> float:
    step, v = trace["step_s"], trace["target_rps"]
    k0, k1 = int((t0 - start) // step), int((t1 - start) // step)
    xs = v[max(0, k0):max(0, k1)]
    return round(sum(xs) / len(xs), 1) if xs else None


def locust_failures(t0: float, t1: float) -> dict:
    req = fail = 0
    for line in open(R / "locust_day7.log", errors="replace"):
        if '"traffic"' not in line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if t0 <= ts(e["time"]) <= t1:
            req += e.get("requests", 0)
            fail += e.get("failures", 0)
    return {"requests": req, "failures": fail}


def instances(state: dict, t_meas0: float, t_meas1: float) -> dict:
    acts = json.loads((R / "day7_asg_activities.json").read_text())["Activities"]
    inst: dict[str, dict] = {}
    for a in acts:
        iid = next((w for w in a["Description"].split() if w.startswith("i-")), None)
        if not iid:
            continue
        d = inst.setdefault(iid, {})
        if a["Description"].startswith("Launching"):
            d["launch"], d["in_service"] = ts(a["StartTime"]), ts(a["EndTime"]) if a.get("EndTime") else None
        elif a["Description"].startswith("Terminating"):
            d["term_start"], d["terminated"] = ts(a["StartTime"]), ts(a["EndTime"]) if a.get("EndTime") else None
    test0 = float(state["TRACE_START"]) - 3 * 600
    out = {}
    for iid, d in inst.items():
        if "launch" not in d or d["launch"] < test0 - 3600:
            continue
        end = d.get("terminated") or d.get("term_start") or datetime.now(timezone.utc).timestamp()
        role = "load_generator" if iid == state.get("LOADGEN") else "web_worker"
        overlap = max(0.0, min(end, t_meas1) - max(d["launch"], t_meas0))
        out[iid] = {"role": role, "launch": utc(d["launch"]), "launch_epoch": d["launch"], "in_service": d.get("in_service") and utc(d["in_service"]),
                    "terminated": d.get("terminated") and utc(d["terminated"]), "hours": round((end - d["launch"]) / 3600, 3),
                    "hours_in_measured_window": round(overlap / 3600, 3)}
    return out


def lead_time(passes: list[dict], i: int, action: str, params: dict) -> float | None:
    """Same rules without the forecast, measured demand, cluster held at the pre-action size."""
    rules = RulesV2(load_rules_params())
    s0 = passes[i]["summary"]
    st, t_act = s0["state"], ts(passes[i]["ts"])
    window: list[float] = []
    for p in passes[i:]:
        t = ts(p["ts"])
        if t - t_act > 900:
            return None
        d = p["summary"].get("demand") or {}
        if d.get("rps_1m") is None:
            continue
        window = (window + [d["rps_1m"]])[-40:]
        o = {"rps_1m": d["rps_1m"], "rps_5m": d.get("rps_5m"), "p95": d.get("p95"), "forecast": None,
             "spec": st["replicas_spec"], "workers": st["workers_ready"] + st.get("workers_joining", 0),
             "workers_ready": st["workers_ready"], "workers_joining": st.get("workers_joining", 0),
             "demand_window": window, "in_cooldown": lambda *_: False, "pods_by_node": None}
        a, prm, _ = rules.decide(o)
        same = a == action and (a != "scale_pods" or prm.get("replicas", 0) >= params.get("replicas", 0))
        if same:
            return t - t_act
    return None


PROJ = re.compile(r"projected 120 s ([\d.]+)")


def fc_inputs(p: dict) -> dict:
    """What the policy saw in one pass: the 120-s linear projection, the forecast (raw peak and the
    conservative peak = raw - validation MAE margin) and the planned demand it used (the max)."""
    sm = p["summary"]
    fc = ((sm.get("monitoring") or {}).get("forecast")) or {}
    reasons = " ".join((sm.get("decision") or {}).get("reasons") or [])
    m = PROJ.search(reasons)
    return {"usable": bool(fc.get("usable")), "why_not_usable": None if fc.get("usable") else fc.get("why"),
            "projected_120s": float(m.group(1)) if m else None, "forecast_raw_peak": fc.get("rps_peak"),
            "forecast_conservative": fc.get("demand_peak_conservative"), "margin": fc.get("val_mae_at_peak"),
            "peak_in_s": fc.get("peak_in_s"),
            "planned": ((sm.get("scaling") or {}).get("policy_detail") or {}).get("planned_rps")}


def forecast_diagnosis(auto: list[dict], ups: list[dict]) -> dict:
    """Why scale-ups were (not) forecast-driven: per scale-up the inputs, and over all autonomous passes
    how often the conservative forecast was the largest input (only then can it drive a decision), and how
    often the RAW forecast was above the projection but the margin pulled it below (held back by margins)."""
    by_t = {utc(ts(p["ts"])): p for p in auto}
    per_up = []
    for u in ups:
        if u["t"] not in by_t:
            continue
        t_up = ts(by_t[u["t"]]["ts"])
        before = [fc_inputs(p) for p in auto if t_up - 600 <= ts(p["ts"]) < t_up]
        per_up.append({"t": u["t"], "action": u["action"], "params": u["params"], **fc_inputs(by_t[u["t"]]),
                       "prev_10min_max_raw_forecast": max((f["forecast_raw_peak"] or 0 for f in before), default=None),
                       "prev_10min_max_conservative_forecast": max((f["forecast_conservative"] or 0 for f in before), default=None),
                       "prev_10min_max_projection": max((f["projected_120s"] or 0 for f in before), default=None)})
    n = usable = cons_above = raw_above_only = 0
    for p in auto:
        f = fc_inputs(p)
        if f["projected_120s"] is None:
            continue
        n += 1
        if not f["usable"]:
            continue
        usable += 1
        if (f["forecast_conservative"] or 0) > f["projected_120s"]:
            cons_above += 1
        elif (f["forecast_raw_peak"] or 0) > f["projected_120s"]:
            raw_above_only += 1
    return {"scale_ups": per_up, "passes": n, "forecast_usable": usable,
            "conservative_forecast_above_projection": cons_above,
            "raw_above_projection_but_margin_pulled_below": raw_above_only}


def main():
    state = load_state()
    start = float(state["TRACE_START"])
    end = start + 4 * DAY_S
    trace = json.loads((HERE / "traces" / "day7_trace.json").read_text())
    passes = [json.loads(line) for line in open(R / "day7_passes.jsonl")]
    auto = [p for p in passes if p["mode"] == "autonomous" and ts(p["ts"]) <= end + 120]
    t0 = ts(auto[0]["ts"])
    actions = json.loads((R / "day7_actions.json").read_text())
    in_win = [a for a in actions if t0 - 60 <= ts(a["ts"]) <= end + 120]
    agent_exec = [a for a in in_win if a["requested_by"] in ("agent", "verifier") and a["status"] not in ("recommended",)]

    out = {"trace_start_utc": utc(start), "measured_from_utc": utc(t0), "measured_to_utc": utc(end),
           "measured_minutes": round((end - t0) / 60, 1), "prices": price_per_hour()}
    out["measured"] = metrics(t0, end)
    out["measured"]["offered_rps_mean"] = offered(trace, start, t0, end)
    out["measured"]["locust"] = locust_failures(t0, end)
    out["per_day"] = {}
    for d in (1, 2, 3):
        a, b = max(t0, start + d * DAY_S), start + (d + 1) * DAY_S
        m = metrics(a, b)
        m.pop("violation_times")
        out["per_day"][trace["days"][d]] = {**m, "offered_rps_mean": offered(trace, start, a, b)}
    out["warmup"] = metrics(start, start + DAY_S)
    out["warmup"].pop("violation_times")
    loop_sla = sum(30 for p in auto if (p["summary"].get("demand") or {}).get("p95") and p["summary"]["demand"]["p95"] > SLA)
    out["measured"]["loop_view_sla_s_approx"] = loop_sla

    inst = instances(state, t0, end)
    w = price_per_hour()["worker_usd_per_hour"]
    web_h = sum(v["hours_in_measured_window"] for v in inst.values() if v["role"] == "web_worker")
    out["instances"] = inst
    out["cost"] = {"web_worker_hours_measured": round(web_h, 3), "web_worker_usd_measured": round(web_h * w, 4),
                   "all_worker_hours_test": round(sum(v["hours"] for v in inst.values()), 3),
                   "all_worker_usd_test": round(sum(v["hours"] for v in inst.values()) * w, 4)}

    counts: dict[str, int] = {}
    for a in in_win:
        k = f"{a['action']} {a['params'].get('delta', a['params'].get('replicas', ''))} {a['requested_by']} {a['status']}"
        counts[k] = counts.get(k, 0) + 1
    out["actions"] = {"by_kind": dict(sorted(counts.items())), "agent_executed": len([a for a in agent_exec if a["status"] in ("success", "rolled_back")]),
                      "verified": sum(1 for a in agent_exec if a["verified"]),
                      "rolled_back": sum(1 for a in agent_exec if a["status"] == "rolled_back"),
                      "list": [{"id": a["id"], "t": utc(ts(a["ts"])), "action": a["action"], "params": a["params"],
                                "by": a["requested_by"], "status": a["status"], "verified": a["verified"],
                                "message": a["message"][:160]} for a in in_win]}

    ups = []
    for i, p in enumerate(auto):
        sc, act = p["summary"].get("scaling") or {}, p["summary"].get("action") or {}
        if sc.get("kind") == "scale_up" and act.get("status") == "success":
            lead = lead_time(auto, i, sc["action"], sc.get("params") or {}) if sc.get("proactive") else None
            ups.append({"t": utc(ts(p["ts"])), "action": sc["action"], "params": sc.get("params"), "trigger": sc.get("trigger"),
                        "proactive": bool(sc.get("proactive")), "action_id": act.get("id"),
                        "lead_s_vs_reactive_rules": None if lead is None else round(lead),
                        "rps_1m": (p["summary"].get("demand") or {}).get("rps_1m"),
                        "p95_ms": None if not (p["summary"].get("demand") or {}).get("p95") else round(p["summary"]["demand"]["p95"] * 1000)})
    out["scale_ups"] = ups
    out["proactive_scale_ups"] = sum(u["proactive"] for u in ups)
    out["forecast_diagnosis"] = forecast_diagnosis(auto, ups)
    out["safety_triggers"] = [u for u in ups if u["trigger"] in ("twin_safety", "sla")]

    nodes = []
    for a in in_win:
        if a["action"] != "scale_nodes" or a["status"] not in ("success", "rolled_back"):
            continue
        t_a = ts(a["ts"])
        e = {"id": a["id"], "t": utc(t_a), "delta": a["params"].get("delta"), "by": a["requested_by"],
             "message": a["message"][:160]}
        if a["params"].get("delta") == 1:
            # the web worker the ASG launched for this request: the first launch at/after it (within 5 min)
            new = sorted((k for k in inst if inst[k]["role"] == "web_worker"
                          and t_a - 5 <= inst[k]["launch_epoch"] <= t_a + 300), key=lambda k: inst[k]["launch_epoch"])
            if new:
                e["instance"] = new[0]
                e["asg_launch"], e["asg_in_service"] = inst[new[0]]["launch"], inst[new[0]]["in_service"]
            w0 = None
            for p in auto:
                if ts(p["ts"]) < t_a:
                    w0 = (p["summary"].get("state") or {}).get("workers_ready", w0)
                elif w0 is not None and (p["summary"].get("state") or {}).get("workers_ready", 0) > w0:
                    e["first_pass_with_worker_ready"] = utc(ts(p["ts"]))
                    e["ready_after_s_pass_resolution"] = round(ts(p["ts"]) - t_a)
                    break
        nodes.append(e)
    out["node_actions"] = nodes

    sp = trace["spike"]
    s0 = start + sp["starts_at_s"]
    s1 = s0 + sp["up_s"] + sp["hold_s"] + sp["down_s"]
    m = metrics(s0 - 60, s1 + 300)
    out["spike"] = {"start_utc": utc(s0), "end_utc": utc(s1), "peak_offered_rps": max(trace["target_rps"]),
                    "window": "spike start - 1 min .. spike end + 5 min", **m,
                    "actions": [x for x in out["actions"]["list"] if s0 - 60 <= ts(f"{datetime.fromtimestamp(s0, timezone.utc):%Y-%m-%d}T{x['t']}+00:00") <= s1 + 300],
                    "passes": [{"t": utc(ts(p["ts"])), "rps": (p["summary"].get("demand") or {}).get("rps_1m"),
                                "p95": (p["summary"].get("demand") or {}).get("p95"),
                                "decision": (p["summary"].get("decision") or {}).get("action"),
                                "params": (p["summary"].get("decision") or {}).get("params"),
                                "trigger": (p["summary"].get("scaling") or {}).get("trigger"),
                                "status": (p["summary"].get("action") or {}).get("status")}
                               for p in auto if s0 - 60 <= ts(p["ts"]) <= s1 + 300]}

    dec = sorted(p["decide_ms"] for p in auto if p["decide_ms"] is not None)
    tot = sorted(p["pass_ms"] for p in auto if p["pass_ms"] is not None)
    q = lambda xs, f: round(xs[min(len(xs) - 1, int(f * (len(xs) - 1)))], 1) if xs else None
    out["latency"] = {"passes": len(auto), "decide_ms_p50": q(dec, .5), "decide_ms_p95": q(dec, .95), "decide_ms_max": q(dec, 1),
                      "pass_ms_p50": q(tot, .5), "pass_ms_p95": q(tot, .95), "pass_ms_max": q(tot, 1),
                      "errors": sum(1 for p in auto if p["summary"].get("errors"))}
    (R / "day7_live_numbers.json").write_text(json.dumps(out, indent=1, default=str))
    print(json.dumps({k: v for k, v in out.items() if k not in ("instances",)}, indent=1, default=str)[:12000])


if __name__ == "__main__":
    main()
