"""Cooldown rules (pure; used by core/actions.py to refuse, and by the decision agent to avoid
re-proposing). Asymmetric since 2026-11-18 (Day 4 scenario a: one shared 120 s cooldown refused
15 scale-ups during a steep ramp):

  kind        applies to                         window                      counted past actions
  pods_up     scale_pods to more (or same) pods  cooldown_scale_up_seconds    scale_pods
  pods_down   scale_pods to fewer pods           cooldown_scale_down_seconds  scale_pods, scale_nodes
  nodes_up    scale_nodes +1                     cooldown_nodes_seconds       scale_nodes
  nodes_down  scale_nodes -1                     cooldown_scale_down_seconds  scale_pods, scale_nodes
  recovery    rollback, restart_pod, replace_node  cooldown_seconds           rollback, restart_pod, replace_node
  block_ip    block_ip                           block_ip_cooldown_seconds    block_ip
  none        wait                               0                            -

Scaling never waits for a recovery action and recovery never waits for scaling (Day 4 e:
replace_node waited 30 s behind a scale-up). Only successful (or still 'pending', i.e. in flight /
interrupted) non-dry-run actions count.

`cooldown_for` reads the actions table (read-only); core/actions.py uses it to refuse, the decision
agent (rules v2 / hybrid) to avoid proposing what would be refused.
"""
from datetime import datetime, timezone

from core.config import settings

RECOVERY = ("rollback", "restart_pod", "replace_node")


def rule(action: str, params: dict | None, replicas_spec: int | None) -> tuple[str, int, tuple[str, ...]]:
    """(kind, window in seconds, actions whose last success starts the window)."""
    params = params or {}
    if action == "scale_pods":
        down = replicas_spec is not None and isinstance(params.get("replicas"), int) \
            and params["replicas"] < replicas_spec
        return (("pods_down", settings.cooldown_scale_down_seconds, ("scale_pods", "scale_nodes")) if down
                else ("pods_up", settings.cooldown_scale_up_seconds, ("scale_pods",)))
    if action == "scale_nodes":
        return (("nodes_down", settings.cooldown_scale_down_seconds, ("scale_pods", "scale_nodes"))
                if params.get("delta") == -1 else ("nodes_up", settings.cooldown_nodes_seconds, ("scale_nodes",)))
    if action in RECOVERY:
        return "recovery", settings.cooldown_seconds, RECOVERY
    if action == "block_ip":
        return "block_ip", settings.block_ip_cooldown_seconds, ("block_ip",)
    return "none", 0, ()


def last_success(session, actions: tuple[str, ...]) -> datetime | None:
    """Time of the last successful (or still 'pending' = in flight / crashed mid-action, so it may have
    changed something), non-dry-run action among `actions`."""
    if not actions:
        return None
    from core.db import Action
    row = (session.query(Action).filter(Action.status.in_(("success", "pending")), Action.dry_run.is_(False),
                                        Action.action.in_(actions))
           .order_by(Action.ts.desc()).first())
    return row.ts if row else None


def cooldown_for(action: str, params: dict, state: dict, session, now: datetime) -> tuple[float, str, int]:
    """(seconds left, kind, window). Asymmetric rules above."""
    kind, window, counted = rule(action, params, state.get("replicas_spec"))
    last = last_success(session, counted)
    if last is None or window == 0:
        return 0.0, kind, window
    if last.tzinfo is None:                                # SQLite returns naive UTC
        last = last.replace(tzinfo=timezone.utc)
    return max(0.0, window - (now - last).total_seconds()), kind, window


def in_cooldown_fn(session_factory=None, replicas_spec: int | None = None, now: datetime | None = None):
    """A callable (action, params) -> bool for policies (rules v2 in_cooldown), read-only."""
    from core.db import get_session
    now = now or datetime.now(timezone.utc)

    def f(action: str, params: dict | None) -> bool:
        with get_session(session_factory) as s:
            return cooldown_for(action, params or {}, {"replicas_spec": replicas_spec}, s, now)[0] > 0
    return f
