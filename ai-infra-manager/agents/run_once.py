"""Run the monitoring, failure and recovery agents once against the live cluster.

Read-only: it only reads Prometheus, the Kubernetes API, the ASG and CloudWatch, and
writes the three reports to the agent_reports table. It changes no infrastructure.

    python -m agents.run_once            print a summary and store the reports
    python -m agents.run_once --json     print the full reports as JSON
    python -m agents.run_once --no-db    do not store
"""

import json
import sys
from datetime import datetime, timezone

from agents import monitoring, recovery
from agents.failure import FailureAgent, collect_observation
from core.metrics import get_current_metrics


def run_once(store: bool = True):
    snapshot = get_current_metrics()
    observation = collect_observation()
    now = datetime.now(timezone.utc)

    reports = [monitoring.run(snapshot)]
    if store:
        from core.db import AgentReportRow, get_session, init_db
        init_db()
        with get_session() as s:
            agent = FailureAgent.load(s)          # open failures from earlier runs
            failure_report = agent.run(observation, now)
            agent.save(s)
    else:
        failure_report = FailureAgent().run(observation, now)
    reports += [failure_report, recovery.run(failure_report)]

    if store:
        with get_session() as s:
            for r in reports:
                s.add(AgentReportRow(ts=r.ts, agent=r.agent, status=r.status,
                                     findings=json.loads(r.model_dump_json())["findings"],
                                     proposed_action=r.proposed_action, confidence=r.confidence))
            s.commit()
    return reports


def summary(reports) -> str:
    mon, fail, rec = reports
    lines = [f"monitoring  {mon.status:8} confidence={mon.confidence}"]
    for name, m in mon.findings["metrics"].items():
        value = "no data" if m["value"] is None else f"{m['value']:.4g}"
        lines.append(f"    {name:20} {value:>10}  {m['status'] or '-'}")
    info = mon.findings["info"]
    lines.append(f"    replicas={info['replicas']} cores={info['cpu_cores'] and round(info['cpu_cores'], 3)} "
                 f"req/s={info['request_rate'] and round(info['request_rate'], 1)} "
                 f"workers={info['worker_nodes']} ec2_cpu%={info['ec2_server_cpu']}")
    lines.append(f"    forecast={mon.findings['forecast']} anomaly_score={mon.findings['anomaly_score']}")
    lines.append(f"failure     {fail.status:8} confidence={fail.confidence} "
                 f"failures={len(fail.findings['failures'])} missing_signals={fail.findings['missing_signals']}")
    for f in fail.findings["failures"]:
        lines.append(f"    {f['severity']:8} {f['type']} {f['target']} first_seen={f['first_seen']}")
    ctx = fail.findings["context"]
    lines.append(f"    context: {ctx['replicas_available']}/{ctx['replicas_spec']} available, "
                 f"image {ctx['current_image']} (rev {ctx['current_revision']}), "
                 f"image_changed_recently={ctx['image_changed_recently']}")
    lines.append(f"recovery    {rec.status:8} proposed_action={rec.proposed_action}")
    for p in rec.findings["proposals"]:
        lines.append(f"    {p['action']} {p['params']} conf={p['confidence']}: {'; '.join(p['reasons'])}")
    return "\n".join(lines)


if __name__ == "__main__":
    reports = run_once(store="--no-db" not in sys.argv)
    if "--json" in sys.argv:
        print(json.dumps([json.loads(r.model_dump_json()) for r in reports], indent=2))
    else:
        print(summary(reports))
