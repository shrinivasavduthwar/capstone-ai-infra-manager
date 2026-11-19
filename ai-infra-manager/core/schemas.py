"""Data contracts passed between agents, the decision step and actions.py.

Check:  python -m core.schemas   (builds one of each and prints it as JSON)
"""

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from core.config import ALLOWED_ACTIONS, Mode

Status = Literal["normal", "warning", "critical"]
Policy = Literal["rules", "rl", "hybrid", "rules_v2", "hybrid_p1"]
ActionName = Literal["scale_pods", "restart_pod", "rollback", "scale_nodes", "replace_node", "block_ip",
                     "wait"]
# success: done | rejected: guardrail/cooldown/mode said no | recommended: logged, not run
# dry_run: would have run | failed: tried and got an error | rolled_back: undone after verify
ActionStatus = Literal["success", "rejected", "recommended", "dry_run", "failed", "rolled_back",
                       "pending"]          # pending: write-ahead row, outcome unknown (crash mid-action)

assert set(ActionName.__args__) == set(ALLOWED_ACTIONS)   # keep both lists in sync


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class AgentReport(BaseModel):
    """What one agent found in one loop iteration."""
    agent: str
    status: Status
    findings: dict[str, Any] = Field(default_factory=dict)
    proposed_action: dict[str, Any] | None = None     # e.g. {"action": "scale_pods", "params": {"replicas": 4}}
    confidence: float = Field(ge=0.0, le=1.0)
    ts: datetime = Field(default_factory=now_utc)


class Decision(BaseModel):
    """The decision agent's choice, with reasons built from real data."""
    action: ActionName
    params: dict[str, Any] = Field(default_factory=dict)
    reasons: list[str]
    simulated: dict[str, Any] | None = None           # digital twin prediction, if checked
    policy: Policy
    mode: Mode
    ts: datetime = Field(default_factory=now_utc)


class ActionResult(BaseModel):
    """What actions.py did (or refused to do)."""
    action_id: int | None = None                      # row id in the actions table
    action: ActionName
    params: dict[str, Any] = Field(default_factory=dict)
    status: ActionStatus
    verified: bool = False
    before: dict[str, Any] = Field(default_factory=dict)
    after: dict[str, Any] = Field(default_factory=dict)
    message: str = ""
    ts: datetime = Field(default_factory=now_utc)


if __name__ == "__main__":
    report = AgentReport(agent="monitoring", status="warning", findings={"cpu_util": 0.85},
                         proposed_action={"action": "scale_pods", "params": {"replicas": 4}},
                         confidence=0.7)
    decision = Decision(action="scale_pods", params={"replicas": 4},
                        reasons=["CPU utilisation 0.85 > 0.80"], policy="rules", mode="recommend")
    result = ActionResult(action="scale_pods", params={"replicas": 4}, status="dry_run")
    for obj in (report, decision, result):
        print(type(obj).__name__, obj.model_dump_json())
    try:
        Decision(action="delete_cluster", reasons=[], policy="rules", mode="recommend")
    except Exception as e:
        print("invalid action rejected:", type(e).__name__)
