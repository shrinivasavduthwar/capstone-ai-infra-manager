"""What the current machines can handle (H3), from the measured step test.

experiments/results/capacity.csv (run overload1, 2026-11-15): web pinned to the server, users +1 every 75 s,
each step stopped after p95 > 300 ms twice in a row. Read ONCE (module import) and never written.

    per-pod capacity  = median of the measured req/s per pod over the steps            (52.7 req/s)
    slots per machine = the pod count at which the server saturated (node_saturated)    (4)
    capacity          = sum over ready machines of min(ready app copies there, slots) x per-pod

The slot limit is measured on the server (m7i-flex.large, which also runs k3s + monitoring); workers
(c7i-flex.large) are given the same limit - an assumption (config pods_per_worker = 4, not measured), which the
API reports in `assumptions`.
"""
import csv
import statistics
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CAP_FILE = ROOT / "experiments" / "results" / "capacity.csv"


@dataclass(frozen=True)
class CapacityModel:
    per_pod_rps: float
    slots_per_machine: int
    saturated_rps: float | None
    source: str
    steps: list = field(default_factory=list)
    assumptions: tuple = ()

    def public(self) -> dict:
        return {"per_pod_rps": self.per_pod_rps, "slots_per_machine": self.slots_per_machine,
                "server_saturated_rps": self.saturated_rps, "source": self.source, "steps": self.steps,
                "assumptions": list(self.assumptions),
                "label": "What the current machines can handle (measured)"}


def load(path: Path = CAP_FILE) -> CapacityModel | None:
    try:
        rows = list(csv.DictReader(open(path)))
    except OSError:
        return None
    if not rows:
        return None
    per_pod = statistics.median(float(r["rps_per_pod"]) for r in rows)
    sat = [r for r in rows if r.get("node_saturated", "").strip().lower() == "true"]
    slots = min(int(r["replicas"]) for r in sat) if sat else max(int(r["replicas"]) for r in rows)
    steps = [{"pods": int(r["replicas"]), "max_rps_within_sla": float(r["max_rps_within_sla"]),
              "rps_per_pod": float(r["rps_per_pod"]), "saturated": r.get("node_saturated") == "True"} for r in rows]
    return CapacityModel(per_pod_rps=round(per_pod, 1), slots_per_machine=slots,
                         saturated_rps=float(sat[0]["max_rps_within_sla"]) if sat else None,
                         source=str(path.relative_to(ROOT)).replace("\\", "/"), steps=steps,
                         assumptions=(f"workers use the server's measured limit of {slots} app copies per machine "
                                      "(not measured on a worker)",))


MODEL = load()


def capacity_rps(pods_per_node: list[int] | None = None, ready_pods: int | None = None,
                 ready_machines: int | None = None, model: CapacityModel | None = None) -> float | None:
    """Requests/s the ready app copies can serve within the SLA. pods_per_node (ready copies per ready machine)
    when known; else ready_pods spread over ready_machines. None when the inputs are missing."""
    m = model or MODEL
    if m is None:
        return None
    if pods_per_node:
        usable = sum(min(int(n), m.slots_per_machine) for n in pods_per_node if n is not None)
    elif ready_pods is not None and ready_machines:
        usable = min(int(ready_pods), m.slots_per_machine * int(ready_machines))
    else:
        return None
    return round(usable * m.per_pod_rps, 1)
