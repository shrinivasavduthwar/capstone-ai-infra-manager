"""Security agent rules. The base observation is a real one (2026-11-15, during Night 2):
capstone-sg open only to the operator's /24 ranges, the admin user with AdministratorAccess,
account-level S3 Block Public Access not configured, web:v1 scanned by Trivy (verdict warn),
Locust's login typos from its pod IP. Each test changes one thing."""

import copy
import json
from pathlib import Path

import pytest

from agents import security
from tests.test_cost import imported_modules

BASE = json.loads((Path(__file__).parent / "fixtures" / "security_obs_live.json").read_text())


@pytest.fixture
def obs():
    return copy.deepcopy(BASE)


def kinds(report, severity=None):
    return [x["kind"] for x in report.findings["findings"] if severity is None or x["severity"] == severity]


def test_live_baseline(obs):
    r = security.evaluate(obs)
    assert r.status == "normal" and r.findings["posture_status"] == "critical"     # 2026-11-25: posture apart
    crit = [x for x in r.findings["findings"] if x["severity"] == "critical"]
    assert [x["target"] for x in crit] == ["user:shrinivas-admin"]          # the admin user, nothing else
    assert "s3_account_block_public_access" in kinds(r, "warning")
    assert "open_security_group" not in kinds(r)
    assert r.findings["vetoes"] == [] and r.proposed_action is None


# ---------- network / IAM / S3 ----------

def test_open_security_group_is_critical(obs):
    obs["security_groups"][0]["rules"].append({"protocol": "tcp", "from": 22, "to": 22, "cidrs": ["0.0.0.0/0"]})
    assert "open_security_group" in kinds(security.evaluate(obs), "critical")


@pytest.mark.parametrize("statement, kind, severity", [
    ({"Effect": "Allow", "Action": "*", "Resource": "*"}, "iam_wildcard_action", "critical"),
    ({"Effect": "Allow", "Action": "s3:*", "Resource": "arn:aws:s3:::x"}, "iam_service_wildcard", "warning"),
    ({"Effect": "Allow", "Action": ["ec2:TerminateInstances"], "Resource": "*"}, "iam_wildcard_resource", "warning"),
    ({"Effect": "Allow", "Action": ["ec2:TerminateInstances"], "Resource": "*",
      "Condition": {"StringEquals": {"aws:ResourceTag/project": "capstone"}}}, "iam_wildcard_resource", "info"),
    ({"Effect": "Allow", "Action": ["ec2:Describe*"], "Resource": "*"}, "iam_wildcard_resource", "info"),
])
def test_iam_policy_classification(statement, kind, severity):
    out = security.check_policy("role:test", "p", {"Statement": [statement]})
    assert (out[0]["kind"], out[0]["severity"]) == (kind, severity)


def test_deny_statements_ignored():
    assert security.check_policy("role:t", "p", {"Statement": [{"Effect": "Deny", "Action": "*", "Resource": "*"}]}) == []


def test_public_bucket_is_critical(obs):
    obs["s3"]["buckets"][0]["policy_public"] = True
    obs["s3"]["buckets"][0]["public_acl_grants"] = ["http://acs.amazonaws.com/groups/global/AllUsers"]
    r = security.evaluate(obs)
    assert kinds(r, "critical").count("s3_public_bucket") == 2


def test_account_block_public_access_on_removes_warning(obs):
    obs["s3"]["account_block"] = {k: True for k in ("BlockPublicAcls", "IgnorePublicAcls",
                                                    "BlockPublicPolicy", "RestrictPublicBuckets")}
    assert "s3_account_block_public_access" not in kinds(security.evaluate(obs))


# ---------- pods ----------

def test_web_pods_are_clean(obs):
    r = security.evaluate(obs)
    assert not [x for x in r.findings["findings"] if x["target"].startswith("demo/")]


def test_privileged_web_pod_is_critical(obs):
    web = next(p for p in obs["pods"] if p["namespace"] == "demo")
    web["containers"][0]["security"]["privileged"] = True
    web["containers"][0]["limits"] = {}
    r = security.evaluate(obs)
    demo = [(x["kind"], x["severity"]) for x in r.findings["findings"] if x["target"].startswith("demo/")]
    assert ("privileged_pod", "critical") in demo and ("missing_limits", "warning") in demo


def test_node_exporter_host_access_is_expected(obs):
    r = security.evaluate(obs)
    ne = [x for x in r.findings["findings"] if x["kind"] == "privileged_pod"]
    assert ne and all(x["severity"] == "info" and "expected" in x["message"] for x in ne)


# ---------- brute-force ----------

ATTACKER = "198.51.100.77"          # faults.sh brute-force (TEST-NET-2)


def attack(obs, failures=300, successes=0, rate=4.5, inc=159.0, ip=ATTACKER):
    bf = obs["brute_force"]
    bf["prom_rate"][ip] = rate
    bf["prom_increase"][ip] = inc
    bf["log_counts"][ip] = {"failures": failures, "successes": successes}
    return security.evaluate(obs)


def test_brute_force_confirmed_proposes_block_ip(obs):
    r = attack(obs)
    bf = next(x for x in r.findings["findings"] if x["kind"] == "brute_force")
    assert bf["severity"] == "critical" and bf["evidence"]["log_failures"] == 300
    assert "lower bound" in bf["message"]
    assert r.proposed_action == {"action": "block_ip", "params": {"ip": ATTACKER, "ttl_minutes": 30}}


def test_success_after_failures_is_flagged(obs):
    r = attack(obs, failures=40, successes=1, rate=0.6, inc=40)
    bf = next(x for x in r.findings["findings"] if x["kind"] == "brute_force")
    assert bf["severity"] == "critical" and "compromised" in bf["message"]


def test_locust_typos_are_not_brute_force(obs):
    r = security.evaluate(obs)                    # 111 failures / 2279 logins from Locust's pod IP
    lf = next(x for x in r.findings["findings"] if x["kind"] == "login_failures")
    assert lf["severity"] == "info" and lf["target"].startswith("10.42.")
    assert r.findings["proposals"] == []


def test_prometheus_alone_does_not_confirm(obs):
    r = attack(obs, failures=5, successes=0, rate=3.0, inc=200)    # pods replaced: few lines left
    assert not [x for x in r.findings["findings"] if x["kind"] == "brute_force"]


def test_private_attacker_is_not_blockable(obs):
    r = attack(obs, ip="10.42.0.99")
    assert r.findings["proposals"] == []
    assert "brute_force_not_blockable" in kinds(r)


# ---------- images and vetoes ----------

def scan(eosl=False, vulns=()):
    return {"Metadata": {"OS": {"Family": "debian", "Name": "10.13", "EOSL": eosl}},
            "Results": [{"Vulnerabilities": [{"VulnerabilityID": f"CVE-{i}", "PkgName": "p", "Severity": s,
                                              "FixedVersion": fix} for i, (s, fix) in enumerate(vulns)]}]}


@pytest.mark.parametrize("report, verdict", [
    (scan(), "ok"),
    (scan(vulns=[("HIGH", "")] * 50 + [("LOW", "")] * 500), "ok"),     # raw totals do not matter
    (scan(vulns=[("CRITICAL", "")]), "warn"),                            # no fix yet
    (scan(vulns=[("HIGH", "1.2")]), "warn"),
    (scan(vulns=[("CRITICAL", "1.2")]), "block"),
    (scan(eosl=True), "block"),
])
def test_trivy_verdict(report, verdict):
    assert security.trivy_verdict(report)["verdict"] == verdict


def test_live_v1_verdict_is_warn(obs):
    current = next(i for i in obs["images"] if i["role"] == "current")
    s = current["summary"]
    assert (s["verdict"], s["critical"], s["eosl"]) == ("warn", 0, False)


def vulnerable(obs, previous_verdict_scan=None):
    current = next(i for i in obs["images"] if i["role"] == "current")
    current.update(ref="docker.io/shrinivas02/web:v1-vulnerable", digest="sha256:bad",
                   summary=security.trivy_verdict(scan(eosl=True, vulns=[("CRITICAL", "2.0")])))
    previous = next(i for i in obs["images"] if i["role"] == "previous")
    previous.update(ref="docker.io/shrinivas02/web:v1", digest=None,
                    summary=security.trivy_verdict(previous_verdict_scan or scan()))
    return security.evaluate(obs)


def test_blocked_image_vetoes_scale_up_and_suggests_rollback(obs):
    v = vulnerable(obs).findings["vetoes"]
    assert v[0]["rule"] == "no_scale_up_of_blocked_image"
    assert set(v[0]["blocks"]) == {"scale_pods_up", "scale_nodes_up"} and v[0]["instead"] == "rollback"


def test_no_rollback_to_blocked_image(obs):
    v = vulnerable(obs, previous_verdict_scan=scan(eosl=True)).findings["vetoes"]
    assert v[0]["instead"] == "wait"
    assert any(x["rule"] == "no_rollback_to_blocked_image" for x in v)


def test_same_previous_image_reported_once(obs):
    r = security.evaluate(obs)
    assert kinds(r).count("image_vulnerabilities") == 1


def test_security_agent_never_imports_actions():
    assert "core.actions" not in imported_modules(security.__file__)
