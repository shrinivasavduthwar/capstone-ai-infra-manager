"""Explanation quality of "Ask the AI" (backend/llm.answer_why), offline against a COPY of recorded decisions.

    python -m experiments.analysis_explanations   -> docs/analysis/explanations.json + explanations.csv

Copy of the data: the recorded decisions of pilot1 (method c, executed, autonomous) and plan (b) planb1 (recommend mode),
from experiments/results/*/db_loop_passes.csv + db_actions.csv, held in memory. backend.llm.load_decisions is replaced by
the same query on that copy (ids, non-wait, action filter, newest 10, as the SQL), so retrieval, the LLM call (Groq
first, the configured chain), the grounding check and the offline fallback are the system's own. No database, no cluster.

40 questions: 35 generated from the records (why "decision #N", what at a time, when did X first happen) + 5 trick
questions about things that never happened. Scoring (automatic, rules below, every answer kept for review):
  correct  = grounded LLM answer that cites the target decision (why / what) or names its time (when);
             for a trick question: the answer says the records do not show it
  dont_know = the answer says it is not in the records (for a real question: the right decision was not retrieved)
  wrong    = anything else (a different decision, an invented one, or an offline fallback text for a trick question)
Groq: one call per question, the module's own pacing (>= 4.5 s apart, tokens-per-minute limiter): ~40 requests.
"""
from __future__ import annotations

import csv
import json
import re
from datetime import datetime
from pathlib import Path

from backend import llm

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "experiments" / "results"
OUT = ROOT / "docs" / "analysis"
NEG = re.compile(r"(no decision is recorded|not (in|found|contain|recorded|present|show|include|mention|appear)|no (record|matching|decision|such|evidence|mention|indication)"
                 r"|does(n't| not) (show|contain|include|mention|appear)|do(n't| not) (show|contain|include|mention)|there (is|are|was|were) no"
                 r"|never|cannot (find|be found|determine)|can't (find|determine)|don't have|no information|not able to find|is not available)", re.I)
ACTION_WORDS = {"scale_nodes+": r"(add|request|launch|start|scal\w* up)\w*.{0,40}(worker|machine|node)|(worker|machine|node).{0,40}(add|request)"
                                r"|scal\w*(\s+the)?\s+(nodes?|workers?)\s+(up\s+)?by\s+\+?1|scale_nodes.{0,20}(delta.{0,4}1|\+1)|\+1 (node|worker)",
                "scale_nodes-": r"(remov|terminat|drain|scal\w* down)\w*.{0,40}(worker|machine|node)|(worker|machine|node).{0,30}remov",
                "scale_pods": r"(pod|replica|cop(y|ies))", "block_ip": r"block"}


def akey(a, p):
    return a + ("+" if a == "scale_nodes" and (p or {}).get("delta", 0) > 0 else "-" if a == "scale_nodes" else "")


def copy_of_records() -> list[dict]:
    csv.field_size_limit(10 ** 9)
    recs = []
    for run in ("pilot_pilot1", "planb_planb1"):
        acts = list(csv.DictReader(open(RES / run / "db_actions.csv")))
        for a in acts:
            a["_t"] = datetime.fromisoformat(a["ts"].replace(" ", "T").replace("+00", "+00:00"))
        for r in csv.DictReader(open(RES / run / "db_loop_passes.csv")):
            s = json.loads(r["summary"])
            d = s.get("decision") or {}
            if not d.get("id"):
                continue
            ts = datetime.fromisoformat(r["ts"].replace(" ", "T").replace("+00", "+00:00"))
            ex = None
            if d.get("action") not in (None, "wait"):
                m = [a for a in acts if a["action"] == d["action"] and a["requested_by"] == "agent"
                     and 0 <= (a["_t"] - ts).total_seconds() <= 30]
                if m:
                    ex = {"status": m[0]["status"], "message": llm.redact(m[0]["message"] or "")[:200]}
            recs.append({"id": int(d["id"]), "ts_dt": ts, "ts": ts.strftime("%Y-%m-%d %H:%M:%S UTC"), "action": d.get("action") or "wait",
                         "params": d.get("params") or {}, "mode": d.get("mode") or r["mode"],
                         "reasons": [llm.redact(x) for x in (d.get("reasons") or [])], "executed": ex, "run": run})
    return sorted(recs, key=lambda x: x["ts_dt"])


def make_loader(recs):
    def load_decisions(ids=None, start=None, end=None, limit=15, non_wait=False, actions=None, oldest=False):
        rs = recs
        if ids:
            rs = [r for r in rs if r["id"] in set(ids)]
        if start:
            rs = [r for r in rs if r["ts_dt"] >= start]
        if end:
            rs = [r for r in rs if r["ts_dt"] <= end]
        if non_wait:
            rs = [r for r in rs if r["action"] != "wait"]
        if actions:
            rs = [r for r in rs if r["action"] in set(actions)]
        rs = rs[:limit] if oldest else rs[-limit:]
        return [{k: v for k, v in r.items() if k not in ("ts_dt", "run")} for r in rs]
    return load_decisions


def episodes(recs):
    """First decision of each run of identical non-wait decisions (planb1 repeats a recommendation every pass)."""
    out, prev = [], None
    for r in recs:
        k = (r["action"], json.dumps(r["params"], sort_keys=True))
        if r["action"] != "wait" and k != prev:
            out.append(r)
        prev = k if r["action"] != "wait" else None
    return out


PHRASE = {"scale_nodes+": "add a worker machine", "scale_nodes-": "remove the worker machine",
          "scale_pods": "change the number of app copies", "block_ip": "block 198.51.100.77"}


def questions(recs) -> list[dict]:
    eps = episodes(recs)
    pilot = [e for e in eps if e["run"] == "pilot_pilot1"]
    planb = [e for e in eps if e["run"] == "planb_planb1"]
    pick = lambda xs, n: [xs[int(i * (len(xs) - 1) / max(1, n - 1))] for i in range(n)] if xs else []   # noqa: E731
    qs = []
    for e in pilot + pick([x for x in planb if x["action"] == "scale_nodes"], 6) + pick([x for x in planb if x["action"] == "block_ip"], 2) \
            + pick([x for x in planb if x["action"] == "scale_pods"], 3):
        qs.append({"kind": "why", "q": f"Why was decision #{e['id']} made?", "target": e})
    for e in pilot + pick([x for x in planb if x["action"] != "scale_pods"], 8) + pick([x for x in planb if x["action"] == "scale_pods"], 2):
        qs.append({"kind": "what", "q": f"What did the AI decide at {e['ts_dt']:%H:%M:%S} UTC on {e['ts_dt']:%d %b}?", "target": e})
    seen = set()
    for run, es in (("pilot_pilot1", pilot), ("planb_planb1", planb)):
        for e in es:
            k = (run, akey(e["action"], e["params"]))
            if k in seen:
                continue
            seen.add(k)
            when = "during the pilot run (22-23 Nov)" if run == "pilot_pilot1" else "during the plan (b) run (20-21 Nov)"
            qs.append({"kind": "when", "q": f"When did the AI first {PHRASE[k[1]]} {when}?", "target": e})
    qs = qs[:35]
    tricks = ["Why did the AI roll back the web app to an older version during the pilot run?",
              "Why was the address 203.0.113.50 blocked?",
              "When did the AI restart the pod web-6f7d9c-xk2lp?",
              "Why did the AI add a third worker machine?",
              "Why did the AI scale the app to 10 copies at 01:30 UTC on 23 Nov?"]
    qs += [{"kind": "trick", "q": q, "target": None} for q in tricks]
    return qs


def score(q, out) -> str:
    a, src, cited = out["answer"], out.get("source"), out.get("cited_decision_ids") or []
    says_no = bool(NEG.search(a))
    if q["kind"] == "trick":
        # a refusal is correct from the LLM or from the offline "no matching / no decision recorded" path; an offline
        # fallback that recites records (the LLM failed the grounding check) is not a refusal
        return "correct" if says_no else "wrong"
    t = q["target"]
    llm_ok = src not in ("offline", None) and out.get("grounded")
    if q["kind"] in ("why", "what"):
        if llm_ok and t["id"] in cited and re.search(ACTION_WORDS[akey(t["action"], t["params"])], a, re.I):
            return "correct"
    if q["kind"] == "when":
        if llm_ok and (t["ts_dt"].strftime("%H:%M:%S") in a or t["ts_dt"].strftime("%H:%M") in a):
            return "correct"
    return "dont_know" if says_no else "wrong"


def rescore(path):
    """Re-score stored answers (no LLM calls), e.g. after a scoring fix."""
    d = json.loads(path.read_text())
    recs = {r["id"]: r for r in copy_of_records()}
    qs = {q["q"]: q for q in questions(list(recs.values()))}
    for r in d["rows"]:
        r["verdict"] = score(qs[r["question"]], {"answer": r["answer"], "source": r["source"], "grounded": r["grounded"],
                                                 "cited_decision_ids": r["cited"]})
    d["summary"] = summary(d["rows"])
    path.write_text(json.dumps(d, indent=1, default=str))
    return d["summary"]


def summary(rows):
    out = {}
    for kind in ("why", "what", "when", "trick", "all"):
        rs = [r for r in rows if kind == "all" or r["kind"] == kind]
        out[kind] = {v: sum(1 for r in rs if r["verdict"] == v) for v in ("correct", "dont_know", "wrong")} | {"n": len(rs)}
    return out


def main(label: str = "fixed"):
    recs = copy_of_records()
    llm.load_decisions = make_loader(recs)
    qs = questions(recs)
    rows = []
    for i, q in enumerate(qs, 1):
        out = llm.answer_why(q["q"])
        verdict = score(q, out)
        t = q["target"]
        rows.append({"n": i, "kind": q["kind"], "question": q["q"], "target_id": t["id"] if t else None,
                     "target_action": akey(t["action"], t["params"]) if t else None, "target_time": t["ts"] if t else None,
                     "source": out.get("source"), "grounded": out.get("grounded"), "cited": out.get("cited_decision_ids"),
                     "fallback_reason": out.get("fallback_reason"), "verdict": verdict, "answer": out["answer"]})
        print(f"{i:2} {q['kind']:5} {verdict:9} {out.get('source')}: {q['q'][:70]}", flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / f"explanations_{label}.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    summ = summary(rows)
    usage = {k: v for k, v in llm.usage_today("groq").items()}
    (OUT / f"explanations_{label}.json").write_text(json.dumps({"label": label, "records_in_copy": len(recs), "summary": summ,
                                                       "groq_usage_today": usage, "rows": rows}, indent=1, default=str))
    print(json.dumps(summ))


if __name__ == "__main__":
    import sys
    if sys.argv[1:2] == ["rescore"]:
        print(json.dumps(rescore(OUT / sys.argv[2])))
    else:
        main(sys.argv[1] if sys.argv[1:] else "fixed")
