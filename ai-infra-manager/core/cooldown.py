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
replace_node waited 30 s behind a scale-up). Only successful, non-dry-run actions count.
"""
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
