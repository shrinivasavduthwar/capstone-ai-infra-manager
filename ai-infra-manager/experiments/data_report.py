"""Data-quality report for one collection run (measured values only).

    python -m experiments.data_report ml/data/collection_night1.csv \
        experiments/results/locust_night1.log experiments/results/collection_log.csv \
        > experiments/results/collection_night1_report.md
"""

import csv
import json
import os
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone

STEP = 15
P95_CAP = 5.0          # largest finite latency bucket in target-app/main.py
NIGHT_SHAPES = ("steady", "ramp", "spike", "wave")
OVERLOAD_SHAPES = ("spikes", "ramp", "wave", "steady")


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def pct(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(q * (len(values) - 1) + 0.5))]


def main(csv_path, locust_log, collection_log):
    rows = list(csv.DictReader(open(csv_path)))
    stamps = [int(r["timestamp"]) for r in rows]
    log = list(csv.DictReader(open(collection_log)))
    pauses, open_pause = [], None
    for e in log:
        if e["event"] == "pause":
            open_pause = when(e["time_utc"])
        elif e["event"] == "resume" and open_pause:
            pauses.append((open_pause, when(e["time_utc"])))
            open_pause = None
    # The log covers every run: this run ended at the first halt/stop after the file starts.
    halt = next((when(e["time_utc"]) for e in log if e["event"] in ("halt", "stop")
                 and when(e["time_utc"]).timestamp() >= stamps[0]), None)
    # Only pause windows that overlap this file (the log covers every run).
    pauses = [(a, b) for a, b in pauses if b.timestamp() >= stamps[0] and a.timestamp() <= stamps[-1]]

    out = ["# Collection run data-quality report", "",
           f"Source: `{csv_path}` (Prometheus query_range, {STEP} s steps). All numbers are measured.", ""]
    first, last = datetime.fromtimestamp(stamps[0]).astimezone(), datetime.fromtimestamp(stamps[-1]).astimezone()
    span = stamps[-1] - stamps[0]
    paused_s = sum((b - a).total_seconds() for a, b in pauses)
    gaps = [(a, b) for a, b in zip(stamps, stamps[1:]) if b - a > STEP]
    out += ["## Size and gaps", "",
            f"- Time range: {rows[0]['time_utc']} to {rows[-1]['time_utc']} ({span / 3600:.2f} h)",
            f"- Rows: {len(rows)} (expected {span // STEP + 1} timestamps; "
            f"{span // STEP + 1 - len(rows)} missing)",
            f"- Excluded pause windows: " + (", ".join(f"{a:%H:%M:%S}Z-{b:%H:%M:%S}Z ({(b - a).seconds} s)"
                                                   for a, b in pauses) or "none"),
            f"- Gaps longer than {STEP} s: {len(gaps)}"]
    for a, b in gaps:
        inside = any(p[0].timestamp() <= a + STEP and b - STEP <= p[1].timestamp() for p in pauses)
        utc = lambda t: datetime.fromtimestamp(t, timezone.utc)
        out.append(f"  - {utc(a):%H:%M:%S}Z -> {utc(b):%H:%M:%S}Z "
                   f"({b - a} s){' = the excluded pause' if inside else ' UNEXPECTED'}")
    empty = {c: sum(1 for r in rows if r[c] == "") for c in rows[0] if c not in ("timestamp", "time_utc")}
    out.append("- Empty cells: " + (", ".join(f"{c}={n}" for c, n in empty.items() if n) or "none"))

    # Locust segments: each lasts until the next one starts (the last until the halt).
    segs = [json.loads(line) for line in open(locust_log) if '"segment"' in line]
    if any("kind" in s for s in segs):                     # mixed_night2: fixed schedule
        SHAPES = tuple(dict.fromkeys(s["shape"] for s in segs))
    else:
        SHAPES = OVERLOAD_SHAPES if any(s["shape"] == "spikes" for s in segs) else NIGHT_SHAPES
    out += ["", "## Load shapes (Locust segments)", "",
            "| # | start (UTC) | shape | planned min | actual min | strength |", "|---|---|---|---|---|---|"]
    per_shape, per_kind = defaultdict(float), defaultdict(float)
    for i, s in enumerate(segs):
        start = when(s["time"])
        end = when(segs[i + 1]["time"]) if i + 1 < len(segs) else halt
        actual = (end - start).total_seconds() / 60 if end else float("nan")
        per_shape[s["shape"]] += actual
        per_kind[s.get("kind", "-")] += actual
        cut = " (cut by halt)" if i + 1 == len(segs) and actual < s["length"] / 60 - 0.5 else ""
        name = f"{s['shape']} ({s['kind']})" if "kind" in s else s["shape"]
        out.append(f"| {i + 1} | {start:%m-%d %H:%M:%S} | {name} | {s['length'] / 60:.0f} | "
                   f"{actual:.1f}{cut} | {s['strength']} |")
    total = sum(per_shape.values())
    counts = Counter(s["shape"] for s in segs)
    if total > 0:
        out += ["", "| shape | segments | minutes | share |", "|---|---|---|---|"]
        for shape in SHAPES:
            out.append(f"| {shape} | {counts[shape]} | {per_shape[shape]:.1f} | {per_shape[shape] / total:.0%} |")
        if "-" not in per_kind:
            out += ["", "| kind | minutes | share |", "|---|---|---|"]
            out += [f"| {k} | {m:.1f} | {m / total:.0%} |" for k, m in per_kind.items()]
    else:
        out.append("(no segments: not a segment-based run)")
    # Night 3 trace replay: Locust logs the scheduled (offered) req/s once per 15 s step
    targets = [json.loads(line) for line in open(locust_log) if '"event": "target"' in line]
    if targets:
        days = sorted({t["day"] for t in targets if "day" in t})
        out += ["", "## Trace replay (offered load from Locust's target lines)", "",
                f"- Target lines: {len(targets)} (steps {targets[0].get('step')}..{targets[-1].get('step')}), "
                f"compressed days seen: {days}",
                f"- Offered req/s: min {min(t['rps'] for t in targets):.1f}, "
                f"max {max(t['rps'] for t in targets):.1f}, "
                f"flash-sale steps: {sum(1 for t in targets if t.get('flash'))}"]

    # Locust's own view (refused connections never reach the app's metrics).
    traffic = [json.loads(line) for line in open(locust_log) if '"traffic"' in line]
    if traffic:
        req, fail = sum(t["requests"] for t in traffic), sum(t["failures"] for t in traffic)
        errs = Counter()
        for t in traffic:
            errs.update(t["errors"])
        out += ["", "## Locust requests and failures", "",
                f"- Requests: {req}, failures: {fail} ({fail / max(req, 1):.2%}); "
                f"minutes with failures: {sum(1 for t in traffic if t['failures'])} of {len(traffic)}",
                "- Failure types: " + (", ".join(f"{k}={v}" for k, v in errs.most_common()) or "none")]

    # Replica counts (spec) over time.
    reps = Counter(r["replicas_spec"] for r in rows if r["replicas_spec"])
    out += ["", "## Time at each replica count (deployment spec)", "",
            "| replicas | minutes | share |", "|---|---|---|"]
    for r in sorted(reps, key=float):
        out.append(f"| {float(r):.0f} | {reps[r] * STEP / 60:.1f} | {reps[r] / len(rows):.0%} |")

    # Value ranges.
    out += ["", "## Value ranges", "", "| signal | min | median | p95 | max |", "|---|---|---|---|---|"]
    for col, unit in (("cpu_cores", "cores"), ("cpu_util", "x request"), ("request_rate", "req/s"),
                      ("p95_latency", "s"), ("node_cpu_busy", "fraction")):
        v = [float(r[col]) for r in rows if r[col] != ""]
        out.append(f"| {col} ({unit}) | {min(v):.3f} | {statistics.median(v):.3f} | {pct(v, 0.95):.3f} | {max(v):.3f} |")
    p95 = [float(r["p95_latency"]) for r in rows if r["p95_latency"] != ""]
    sla = sum(1 for v in p95 if v > 0.3)
    out.append(f"\n- Samples with p95 > 300 ms (SLA): {sla} of {len(p95)} = {sla * STEP} s "
               f"({sla * STEP / 60:.1f} min, {sla / len(p95):.1%} of the run)")
    out.append("- p95 distribution: " + ", ".join(f"p{int(q * 100)}={pct(p95, q):.3f} s"
                                                    for q in (0.5, 0.9, 0.95, 0.99)) + f", max={max(p95):.3f} s")
    edges = [0, 0.15, 0.2, 0.3, 0.5, 1.0, 2.0, float("inf")]
    hist = [sum(1 for v in p95 if a <= v < b) for a, b in zip(edges, edges[1:])]
    out.append("- p95 histogram (s): " + ", ".join(
        f"[{a:g}-{'inf' if b == float('inf') else f'{b:g}'}): {n}" for a, b, n in zip(edges, edges[1:], hist)))
    by_rep = defaultdict(list)
    for r in rows:
        if r["p95_latency"] and r["replicas_spec"]:
            by_rep[float(r["replicas_spec"])].append(float(r["p95_latency"]))
    out += ["", "| replicas | max p95 (s) | median p95 (s) | SLA violation seconds |", "|---|---|---|---|"]
    for k, v in sorted(by_rep.items()):
        out.append(f"| {k:.0f} | {max(v):.3f} | {statistics.median(v):.3f} | {sum(1 for x in v if x > 0.3) * STEP} |")
    out.append(f"- p95 is capped at {P95_CAP:g} s: the app's largest finite histogram bucket is 5 s, so "
               f"histogram_quantile returns 5.0 whenever more than 5% of requests took longer. "
               f"Samples at the cap: {sum(1 for v in p95 if v >= P95_CAP)} (true p95 there is >= 5 s, unknown).")
    # restarts = sum of the restart counters of the pods that exist at that moment; it drops when
    # pods are deleted (scale-down), so count only the increases.
    rs = [float(r["restarts"]) for r in rows if r["restarts"] != ""]
    new_restarts = sum(max(0.0, b - a) for a, b in zip(rs, rs[1:]))
    out.append(f"- Container restarts: {new_restarts:.0f} new restarts during the run "
               f"(sum of counter increases; highest summed counter {max(rs):.0f})")

    # Flags.
    if targets:
        # Trace replay (Night 3): fixed replicas, no saturation wanted, every schedule step logged.
        flags = []
        used = sorted(k for k in reps if reps[k])
        if len(used) > 1:
            flags.append(f"replica count changed during a fixed-replica run: {used}")
        if sla:
            flags.append(f"{sla} samples with p95 > 300 ms: served load may be below offered there")
        steps = {t.get("step") for t in targets}
        expected = int(os.getenv("TRACE_STEPS", "2880"))
        if len(steps) < expected:
            flags.append(f"{expected - len(steps)} of {expected} schedule steps have no target line")
    else:
        flags = [f"no `{s}` segment" for s in SHAPES if not counts[s]]
        flags += [f"replica count {n} never used" for n in range(2, 7) if str(float(n)) not in reps]
        complete_spikes = [i for i, s in enumerate(segs) if s["shape"] in ("spike", "spikes") and i + 1 < len(segs)]
        if not complete_spikes:
            flags.append("no complete spike segment")
        if sla == 0:
            flags.append("no SLA violations at all: the twin never sees latency above 300 ms")
    if new_restarts:
        flags.append(f"{new_restarts:.0f} container restarts: check termination reasons before using this data")
    out += ["", "## Flags", ""] + ([f"- {f}" for f in flags] or ["- none"])
    print("\n".join(out))


if __name__ == "__main__":
    main(*sys.argv[1:4])
