"""Operator-confirmed action requests from the dashboard (Ask the AI -> Review -> Confirm).

The ONLY backend module that imports core.actions, and only inside request(). The route that calls it checks the
Operator role on the server (backend/stratus/router.py require_operator). core.actions.execute then applies every
guardrail, the mode/cooldown rules, the write-ahead audit (Postgres + S3) and refuses when the audit DB is down.
No new action types: only the existing allowed actions (core.config.ALLOWED_ACTIONS) except `wait`.
"""
from __future__ import annotations

from core.config import ALLOWED_ACTIONS

REQUESTABLE = tuple(a for a in ALLOWED_ACTIONS if a != "wait")


def request(action: str, params: dict, username: str) -> dict:
    if action not in REQUESTABLE:
        return {"status": "rejected", "message": f"unknown action {action!r}; allowed: {', '.join(REQUESTABLE)}",
                "applied": False}
    from core.actions import execute                 # lazy: no import path from the read-only routes
    r = execute(action, dict(params or {}), requested_by="human")
    out = r.model_dump(mode="json")
    out["requested_by_user"] = username
    out["applied"] = r.status in ("success", "pending")
    return out
