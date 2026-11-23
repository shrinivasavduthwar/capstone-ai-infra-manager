"""PostgreSQL tables (SQLAlchemy 2.0) and a session helper.

Tables: users, metrics, agent_reports, decisions, actions, experiments,
        open_failures (active failures, so the failure agent's dedup survives restarts).

Usage:
    from core.db import init_db, get_session, Action
    init_db()                       # creates missing tables (safe to re-run)
    with get_session() as s:
        s.add(Action(...)); s.commit()
Check:  python -m core.db           (creates tables, writes + reads + deletes one row each)
"""

from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import (JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text,
                        UniqueConstraint, create_engine, inspect, text)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from core.config import settings


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), default="viewer")      # viewer | admin
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class Metric(Base):
    """One snapshot of the cluster per loop iteration (one column per signal)."""
    __tablename__ = "metrics"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, index=True)
    cpu_util: Mapped[float | None] = mapped_column(Float)          # cores used / cores requested
    cpu_cores: Mapped[float | None] = mapped_column(Float)         # demand: total cores used
    memory_bytes: Mapped[float | None] = mapped_column(Float)
    request_rate: Mapped[float | None] = mapped_column(Float)      # req/s
    p95_latency: Mapped[float | None] = mapped_column(Float)       # seconds
    net_rx_bytes: Mapped[float | None] = mapped_column(Float)      # bytes/s
    net_tx_bytes: Mapped[float | None] = mapped_column(Float)
    data_disk_max_bytes: Mapped[float | None] = mapped_column(Float)   # fullest /data volume
    node_disk_used_frac: Mapped[float | None] = mapped_column(Float)
    replicas: Mapped[int | None] = mapped_column(Integer)
    restarts: Mapped[int | None] = mapped_column(Integer)
    worker_nodes: Mapped[int | None] = mapped_column(Integer)
    ec2_cpu: Mapped[float | None] = mapped_column(Float)            # CloudWatch %, server
    extra: Mapped[dict] = mapped_column(JSON, default=dict)        # e.g. login failures by IP


class AgentReportRow(Base):
    __tablename__ = "agent_reports"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, index=True)
    agent: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(10))
    findings: Mapped[dict] = mapped_column(JSON, default=dict)
    proposed_action: Mapped[dict | None] = mapped_column(JSON)
    confidence: Mapped[float] = mapped_column(Float)


class DecisionRow(Base):
    __tablename__ = "decisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, index=True)
    action: Mapped[str] = mapped_column(String(20))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    simulated: Mapped[dict | None] = mapped_column(JSON)
    policy: Mapped[str] = mapped_column(String(10))
    mode: Mapped[str] = mapped_column(String(12))


class Action(Base):
    """Every action request, including refused ones (audit trail)."""
    __tablename__ = "actions"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, index=True)
    decision_id: Mapped[int | None] = mapped_column(ForeignKey("decisions.id"))
    action: Mapped[str] = mapped_column(String(20))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    requested_by: Mapped[str] = mapped_column(String(20))         # human | agent | verifier | teardown
    # who exactly, for requests from the dashboard (2026-11-24): the logged-in username and role. NULL for the
    # agent/verifier/CLI requests. requested_by keeps its meaning ("human" = not subject to the loop's mode).
    actor: Mapped[str | None] = mapped_column(String(64))
    actor_role: Mapped[str | None] = mapped_column(String(20))
    mode: Mapped[str] = mapped_column(String(12))
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(12), index=True)
    message: Mapped[str] = mapped_column(Text, default="")
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    before: Mapped[dict] = mapped_column(JSON, default=dict)
    after: Mapped[dict] = mapped_column(JSON, default=dict)
    s3_key: Mapped[str | None] = mapped_column(String(255))


class LoopPass(Base):
    """One agent-loop pass (Day 7): what every agent saw and decided, with timings, so a run can be
    replayed later (dashboard). `summary` is the same JSON as the loop's --out line."""
    __tablename__ = "loop_passes"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, index=True)
    decision_id: Mapped[int | None] = mapped_column(ForeignKey("decisions.id"))
    policy: Mapped[str] = mapped_column(String(12))
    mode: Mapped[str] = mapped_column(String(12))
    pass_ms: Mapped[float | None] = mapped_column(Float)          # collect .. verify
    decide_ms: Mapped[float | None] = mapped_column(Float)        # decision node: agent + DB row
    summary: Mapped[dict] = mapped_column(JSON, default=dict)


class OpenFailure(Base):
    """Failures that are still active, so dedup survives a loop restart / run_once.
    A row is deleted when the failure is no longer detected (resolved)."""
    __tablename__ = "open_failures"
    __table_args__ = (UniqueConstraint("type", "target"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(30))
    target: Mapped[str] = mapped_column(String(100))
    first_seen: Mapped[str] = mapped_column(String(40))          # ISO time, as in the finding
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    seen_count: Mapped[int] = mapped_column(Integer, default=1)
    finding: Mapped[dict] = mapped_column(JSON, default=dict)    # latest full finding


class KnownGood(Base):
    """Images of the web Deployment that PASSED verification (Day 7 fix): the rollout was complete
    (all replicas updated + available), no crash / OOM / image-pull failure, p95 within the SLA, held
    for settings.known_good_after_seconds. Written by the agent loop (a DB row, not an infrastructure
    change); read by core.actions' rollback, which only ever rolls back TO the newest such image."""
    __tablename__ = "known_good"
    id: Mapped[int] = mapped_column(primary_key=True)
    image: Mapped[str] = mapped_column(String(200), unique=True)
    revision: Mapped[str | None] = mapped_column(String(20))
    first_verified: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    last_verified: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, index=True)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)


def known_good_images(session) -> list[str]:
    """Known-good web images, most recently verified first."""
    return [r.image for r in session.query(KnownGood).order_by(KnownGood.last_verified.desc()).all()]


class InfraEvent(Base):
    """Node / pod lifecycle events seen by the dashboard backend's READ-ONLY Kubernetes watch (Stratus H2):
    node.provisioning|ready|draining|removed, pod.pending|ready|terminating|failed. Recorded so later runs can be
    replayed with the infrastructure animation. decision_id when the audit links the change to an action."""
    __tablename__ = "infra_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, index=True)
    kind: Mapped[str] = mapped_column(String(30))
    name: Mapped[str] = mapped_column(String(120))
    node: Mapped[str | None] = mapped_column(String(120))
    decision_id: Mapped[int | None] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(JSON, default=dict)


class Experiment(Base):
    __tablename__ = "experiments"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    setup: Mapped[str] = mapped_column(String(30))       # threshold | hpa | aws_target | ours ...
    scenario: Mapped[str] = mapped_column(String(30))    # steady | ramp | spike | wave ...
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    results: Mapped[dict] = mapped_column(JSON, default=dict)   # measured values only
    notes: Mapped[str] = mapped_column(Text, default="")


engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db(bind=None) -> list[str]:
    """Create any missing tables. Returns the table names now in the database."""
    bind = bind or engine
    Base.metadata.create_all(bind)
    add_missing_columns(bind)
    return sorted(inspect(bind).get_table_names())


# Columns added to existing tables after they were first created (create_all never alters a table).
# Additive and nullable only, so old rows and older code keep working.
ADDED_COLUMNS = {"actions": {"actor": "VARCHAR(64)", "actor_role": "VARCHAR(20)"}}


def add_missing_columns(bind) -> list[str]:
    added = []
    insp = inspect(bind)
    for table, cols in ADDED_COLUMNS.items():
        if table not in insp.get_table_names():
            continue
        have = {c["name"] for c in insp.get_columns(table)}
        for name, ddl in cols.items():
            if name not in have:
                with bind.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                added.append(f"{table}.{name}")
    return added


@contextmanager
def get_session(session_factory=None):
    session = (session_factory or SessionLocal)()
    try:
        yield session
    finally:
        session.close()


if __name__ == "__main__":
    print("tables:", init_db())
    with get_session() as s:
        rows = [
            User(username="_selftest", password_hash="x"),
            Metric(cpu_cores=0.4, request_rate=20.0, replicas=3, extra={"login_failures": {"1.2.3.4": 0.1}}),
            AgentReportRow(agent="selftest", status="normal", findings={"ok": True}, confidence=1.0),
            DecisionRow(action="wait", reasons=["self test"], policy="rules", mode="recommend"),
            Experiment(name="_selftest", setup="none", scenario="none", started_at=now_utc()),
        ]
        s.add_all(rows)
        s.flush()
        rows.append(Action(decision_id=rows[3].id, action="wait", requested_by="human",
                           mode="recommend", status="success", before={"replicas": 3}))
        s.add(rows[-1])
        s.commit()
        for r in rows:
            back = s.get(type(r), r.id)
            print(f"  {type(r).__tablename__:14} id={back.id} read back ok")
        for r in reversed(rows):
            s.delete(r)
        s.commit()
        print("self-test rows deleted")
