"""Scenario f: block_ip timing from the probe CSVs (measured only).

    python -m experiments.day4_block_report
"""
import csv
import json
from collections import Counter
from datetime import datetime

R = "experiments/results"


def t(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def main():
    probe = list(csv.DictReader(open(f"{R}/day4_f_probe.csv")))
    files = list(csv.DictReader(open(f"{R}/day4_f_files.csv")))
    cm_written = expiry = None
    rejections = Counter()
    for line in open(f"{R}/day4_f.jsonl"):
        p = json.loads(line)
        a = p.get("action") or {}
        if p["decision"]["action"] == "block_ip":
            if a.get("status") == "success" and cm_written is None:
                cm_written = p["time"]
            elif a.get("status") == "rejected":
                rejections[a["message"].split(":")[0][:80]] += 1
    print(f"block_ip success pass: {cm_written}")
    print(f"later block_ip proposals rejected: {dict(rejections)}")
    att = Counter(r["attacker_code"] for r in probe)
    oth = Counter(r["other_code"] for r in probe)
    print(f"probe samples {len(probe)} ({probe[0]['time']} - {probe[-1]['time']}); attacker codes {dict(att)}; "
          f"other client codes {dict(oth)}")
    first403 = next((r["time"] for r in probe if r["attacker_code"] == "403"), None)
    # last 200 for the attacker while blocked = a pod without the file yet
    after = [r for r in probe if first403 and r["time"] >= first403]
    steady = None
    for i, r in enumerate(after):
        if all(x["attacker_code"] == "403" for x in after[i:i + 15]):
            steady = r["time"]
            break
    last403 = max((r["time"] for r in probe if r["attacker_code"] == "403"), default=None)
    first200_after = next((r["time"] for r in probe if last403 and r["time"] > last403 and r["attacker_code"] == "200"), None)
    print(f"first 403: {first403}; 403 on every request from: {steady}; last 403: {last403}; "
          f"first 200 after that: {first200_after}")
    pods = sorted({r["pod"] for r in files})
    for pod in pods:
        rows = [r for r in files if r["pod"] == pod]
        seen = next((r["time"] for r in rows if r["has_ip"] == "yes"), None)
        expiry = expiry or next((r["expiry"] for r in rows if r["expiry"]), None)
        print(f"  {pod}: file with the IP first seen {seen}")
    print(f"expiry in the ConfigMap: {expiry}")
    if first403 and cm_written:
        print(f"attacker 403 after the agent's pass started: {(t(first403) - t(cm_written)).total_seconds():.0f} s")
    if expiry and first200_after:
        print(f"attacker allowed again {(t(first200_after) - t(expiry)).total_seconds():.0f} s after the expiry time")


if __name__ == "__main__":
    main()
