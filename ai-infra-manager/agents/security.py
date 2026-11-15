"""Security agent: findings, a brute-force response, and vetoes the decision agent must respect.

Read-only (it proposes; core.actions acts).

    evaluate(obs, now) -> AgentReport    pure, used by tests
    collect() -> obs                     AWS posture (cached), Kubernetes pods, Prometheus, app logs, Trivy
    run() -> AgentReport

Checks
  network      security-group rules open to 0.0.0.0/0 or ::/0
  iam          the EC2 role and every IAM user (attached, inline and group policies):
               Action "*" = critical; "service:*" = warning; Resource "*" on non-read actions
               without a Condition = warning; read-only wildcards (Describe*/Get*/List*) = info
  s3           account-level Block Public Access off; per bucket: public policy, public ACL grants,
               bucket Block Public Access off
  pods         namespaces we own: privileged / host namespaces, may run as root, missing limits
  brute-force  per-IP failure rate from Prometheus (a LOWER BOUND: counters reset when pods are
               replaced) confirmed with exact counts from the app's JSON login log lines:
               confirmed = >= bf_confirm_failures failures in the window AND failure ratio >= 0.5
               (Locust's 5% typos from its pod IP are not an attack) -> propose block_ip
  images       Trivy scan of every running image digest (cached by digest). Verdict:
               block = EOSL OS or a CRITICAL with a fix available; warn = unfixed CRITICAL or a
               fixable HIGH; ok otherwise. Raw totals are not used (CLAUDE.md, Trivy note).
Vetoes (findings["vetoes"]; the decision agent applies them last)
  - image verdict "block": no scale-up of pods or nodes (it would spread that image); propose
    rollback when the previous revision's image is not "block"
  - never roll back TO an image whose verdict is "block"
"""

import ipaddress
import json
import subprocess
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from core.config import ROOT, settings
from core.schemas import AgentReport

RANK = {"info": 0, "warning": 1, "critical": 2}
OWN_NAMESPACES = ("demo", "loadgen", "monitoring")
# Expected by design (documented), reported as info instead of warning/critical.
EXPECTED = {("monitoring", "node-exporter"): "node-exporter needs hostNetwork/hostPID to read node metrics"}
READ_VERBS = ("Describe", "Get", "List")
TRIVY_IMAGE = "aquasec/trivy:0.76.2"
TRIVY_CACHE = ROOT / ".cache" / "trivy"
BF_WINDOW_MINUTES = 10
BF_CONFIRM_FAILURES = 30
BF_CRITICAL_FAILURES = 100
BF_MIN_FAILURE_RATIO = 0.5
BLOCK_TTL_MINUTES = 30


def f(kind, severity, target, message, **evidence):
    return {"kind": kind, "severity": severity, "target": target, "message": message, "evidence": evidence}


def as_list(x):
    return x if isinstance(x, list) else [x]


# ===================== pure checks =====================

def check_security_groups(groups: list[dict]) -> list[dict]:
    out = []
    for g in groups:
        for rule in g["rules"]:
            open_to = [c for c in rule["cidrs"] if c in ("0.0.0.0/0", "::/0")]
            if open_to:
                ports = "all" if rule["protocol"] == "-1" else f"{rule['from']}-{rule['to']}/{rule['protocol']}"
                out.append(f("open_security_group", "critical", g["name"],
                             f"{g['name']} allows {ports} from {', '.join(open_to)}", rule=rule))
    return out


def check_policy(principal: str, policy_name: str, document: dict) -> list[dict]:
    out = []
    for st in as_list(document.get("Statement", [])):
        if st.get("Effect") != "Allow":
            continue
        actions, resources = as_list(st.get("Action", [])), as_list(st.get("Resource", []))
        sid = st.get("Sid") or "-"
        where = f"{principal} / {policy_name} / {sid}"
        if "*" in actions:
            sev = "critical"
            out.append(f("iam_wildcard_action", sev, principal,
                         f"{where}: Action \"*\" on Resource {resources} (full access)",
                         policy=policy_name, sid=sid))
            continue
        service_wide = [a for a in actions if a.endswith(":*")]
        if service_wide:
            out.append(f("iam_service_wildcard", "warning", principal,
                         f"{where}: all actions of {', '.join(service_wide)}", policy=policy_name, sid=sid))
        if "*" in resources:
            writes = [a for a in actions if not any(a.split(":")[-1].startswith(v) for v in READ_VERBS)]
            if writes and not st.get("Condition"):
                out.append(f("iam_wildcard_resource", "warning", principal,
                             f"{where}: {', '.join(writes)} on Resource \"*\" without a Condition",
                             policy=policy_name, sid=sid))
            else:
                note = "with a Condition" if writes else "read-only actions"
                out.append(f("iam_wildcard_resource", "info", principal,
                             f"{where}: Resource \"*\" ({note})", policy=policy_name, sid=sid))
    return out


def check_iam(iam: dict) -> list[dict]:
    out = []
    for principal in iam["principals"]:
        for pol in principal["policies"]:
            out += check_policy(f"{principal['type']}:{principal['name']}", pol["name"], pol["document"])
    return out


def check_s3(s3: dict) -> list[dict]:
    out = []
    acct = s3.get("account_block")
    if acct is None or not all(acct.values()):
        out.append(f("s3_account_block_public_access", "warning", "account",
                     "account-level S3 Block Public Access is not fully enabled"
                     + (" (not configured)" if acct is None else f": {acct}")))
    for b in s3["buckets"]:
        if b.get("policy_public"):
            out.append(f("s3_public_bucket", "critical", b["name"], f"bucket {b['name']} policy is public"))
        if b.get("public_acl_grants"):
            out.append(f("s3_public_bucket", "critical", b["name"],
                         f"bucket {b['name']} ACL grants {b['public_acl_grants']}"))
        block = b.get("block")
        if block is None or not all(block.values()):
            out.append(f("s3_bucket_block_public_access", "warning", b["name"],
                         f"bucket {b['name']} Block Public Access not fully enabled: {block}"))
    return out


def check_pods(pods: list[dict]) -> list[dict]:
    out = []
    for p in pods:
        expected = next((why for (ns, part), why in EXPECTED.items()
                         if p["namespace"] == ns and part in p["name"]), None)
        target = f"{p['namespace']}/{p['owner']}"
        for c in p["containers"]:
            sc = c["security"]
            if sc.get("privileged") or p.get("host_network") or p.get("host_pid"):
                what = [k for k, v in (("privileged", sc.get("privileged")), ("hostNetwork", p.get("host_network")),
                                       ("hostPID", p.get("host_pid"))) if v]
                out.append(f("privileged_pod", "info" if expected else "critical", target,
                             f"{target} container {c['name']}: {', '.join(what)}"
                             + (f" (expected: {expected})" if expected else ""), container=c["name"]))
            non_root = sc.get("run_as_non_root") or (sc.get("run_as_user") or 0) > 0
            if not non_root:
                out.append(f("may_run_as_root", "info" if expected else "warning", target,
                             f"{target} container {c['name']}: no runAsNonRoot / non-zero runAsUser "
                             "(runs as the image's user, possibly root)", container=c["name"]))
            missing = [r for r in ("cpu", "memory") if r not in c["limits"]]
            if missing:
                out.append(f("missing_limits", "warning", target,
                             f"{target} container {c['name']}: no {' / '.join(missing)} limit",
                             container=c["name"]))
    # One finding per (kind, target, container): pods of the same Deployment repeat.
    unique = {}
    for x in out:
        unique.setdefault((x["kind"], x["target"], x["evidence"].get("container")), x)
    return list(unique.values())


def ip_blockable(ip: str) -> bool:
    """Mirror of core.actions' block_ip guardrail (the agent only proposes blockable IPs)."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return not any(addr in ipaddress.ip_network(n) for n in settings.never_block_cidrs)


def check_brute_force(bf: dict) -> tuple[list[dict], list[dict]]:
    findings, proposals = [], []
    prom_rate, prom_10m, logs = bf.get("prom_rate", {}), bf.get("prom_increase", {}), bf.get("log_counts", {})
    for ip in sorted(set(prom_rate) | set(prom_10m) | set(logs)):
        rate, inc = prom_rate.get(ip) or 0.0, prom_10m.get(ip) or 0.0
        fails = logs.get(ip, {}).get("failures", 0)
        ok = logs.get(ip, {}).get("successes", 0)
        if rate < settings.th_login_fail_rate[0] and inc < BF_CONFIRM_FAILURES and fails < BF_CONFIRM_FAILURES:
            continue
        ratio = fails / (fails + ok) if fails + ok else 0.0
        confirmed = fails >= BF_CONFIRM_FAILURES and ratio >= BF_MIN_FAILURE_RATIO
        evidence = {"prometheus_rate_per_s": round(rate, 3), "prometheus_increase_10m_lower_bound": round(inc, 1),
                    "log_failures": fails, "log_successes": ok, "failure_ratio": round(ratio, 3),
                    "window_minutes": BF_WINDOW_MINUTES, "logs_from_pods": bf.get("log_pods", [])}
        if not confirmed:
            why = (f"failure ratio {ratio:.0%} is normal traffic (typos)" if fails >= BF_CONFIRM_FAILURES
                   else f"only {fails} failures in the app logs")
            findings.append(f("login_failures", "info", ip, f"{ip}: elevated login failures but not brute-force: {why}",
                              **evidence))
            continue
        severe = fails >= BF_CRITICAL_FAILURES or rate >= settings.th_login_fail_rate[1] or ok > 0
        msg = (f"brute-force from {ip}: {fails} failed logins in {BF_WINDOW_MINUTES} min (app logs, exact), "
               f"{ratio:.0%} failure ratio; Prometheus shows >= {inc:.0f} (lower bound, counters reset on pod "
               f"replacement), {rate:.2f}/s now")
        if ok:
            msg += f"; {ok} SUCCESSFUL login(s) from the same IP - possible compromised account"
        findings.append(f("brute_force", "critical" if severe else "warning", ip, msg, **evidence))
        if ip_blockable(ip):
            proposals.append({"action": "block_ip", "params": {"ip": ip, "ttl_minutes": BLOCK_TTL_MINUTES},
                              "confidence": 0.9 if severe else 0.75, "kind": "brute_force",
                              "reasons": [msg, f"block {ip} for {BLOCK_TTL_MINUTES} min (auto-expires)"]})
        else:
            findings.append(f("brute_force_not_blockable", "warning", ip,
                              f"{ip} is in a protected range ({', '.join(settings.never_block_cidrs)}); "
                              "a human must investigate"))
    return findings, proposals


def trivy_verdict(scan: dict) -> dict:
    """Summary of one Trivy JSON report: judge by CRITICAL, EOSL and fix availability."""
    os_meta = (scan.get("Metadata") or {}).get("OS") or {}
    counts, crit_fix, high_fix, crit_ids = Counter(), 0, 0, []
    for res in scan.get("Results") or []:
        for v in res.get("Vulnerabilities") or []:
            sev = v.get("Severity", "UNKNOWN")
            counts[sev] += 1
            if v.get("FixedVersion"):
                if sev == "CRITICAL":
                    crit_fix += 1
                    crit_ids.append(f"{v.get('VulnerabilityID')} ({v.get('PkgName')} -> {v.get('FixedVersion')})")
                elif sev == "HIGH":
                    high_fix += 1
    eosl = bool(os_meta.get("EOSL"))
    if eosl or crit_fix:
        verdict = "block"
    elif counts["CRITICAL"] or high_fix:
        verdict = "warn"
    else:
        verdict = "ok"
    return {"verdict": verdict, "os": f"{os_meta.get('Family', '?')} {os_meta.get('Name', '?')}", "eosl": eosl,
            "critical": counts["CRITICAL"], "critical_fixable": crit_fix, "high": counts["HIGH"],
            "high_fixable": high_fix, "total": sum(counts.values()), "critical_fixable_examples": crit_ids[:5]}


def check_images(images: list[dict]) -> list[dict]:
    out = []
    current_digests = {i.get("digest") for i in images if i["role"] == "current"}
    for img in images:
        if img["role"] == "previous" and img.get("digest") in current_digests:
            continue                                   # same image as now: already reported
        s = img.get("summary")
        if s is None:
            out.append(f("image_not_scanned", "info", img["ref"], f"{img['ref']}: no Trivy result ({img.get('error')})"))
            continue
        sev = {"block": "critical", "warn": "warning", "ok": "info"}[s["verdict"]]
        why = []
        if s["eosl"]:
            why.append(f"OS {s['os']} is end-of-life (EOSL)")
        if s["critical_fixable"]:
            why.append(f"{s['critical_fixable']} CRITICAL with a fix available")
        if s["critical"] - s["critical_fixable"]:
            why.append(f"{s['critical'] - s['critical_fixable']} CRITICAL without a fix yet")
        if s["high_fixable"]:
            why.append(f"{s['high_fixable']} fixable HIGH")
        out.append(f("image_vulnerabilities", sev, img["ref"],
                     f"{img['ref']} ({img['role']}): verdict {s['verdict']}; " + ("; ".join(why) or "no CRITICAL, not EOSL")
                     + f" ({s['total']} findings in total, not used for the verdict)", digest=img.get("digest"), **s))
    return out


def vetoes(images: list[dict]) -> list[dict]:
    out = []
    by_role = {i["role"]: i for i in images if i.get("summary")}
    current, previous = by_role.get("current"), by_role.get("previous")
    if current and current["summary"]["verdict"] == "block":
        alt = ("rollback" if previous and previous["summary"]["verdict"] != "block" else "wait")
        out.append({"rule": "no_scale_up_of_blocked_image", "blocks": ["scale_pods_up", "scale_nodes_up"],
                    "instead": alt,
                    "reason": f"running image {current['ref']} has verdict block "
                              f"(EOSL={current['summary']['eosl']}, fixable CRITICAL="
                              f"{current['summary']['critical_fixable']}); scaling up would spread it"
                              + (f"; previous image {previous['ref']} is {previous['summary']['verdict']}"
                                 if previous else "")})
    if previous and previous["summary"]["verdict"] == "block":
        out.append({"rule": "no_rollback_to_blocked_image", "blocks": ["rollback"], "instead": "wait",
                    "reason": f"previous image {previous['ref']} has verdict block"})
    return out


def evaluate(obs: dict, now: datetime | None = None) -> AgentReport:
    findings = (check_security_groups(obs.get("security_groups", [])) + check_iam(obs.get("iam", {"principals": []}))
                + check_s3(obs.get("s3", {"account_block": {}, "buckets": []})) + check_pods(obs.get("pods", [])))
    bf_findings, proposals = check_brute_force(obs.get("brute_force", {}))
    findings += bf_findings + check_images(obs.get("images", []))
    findings.sort(key=lambda x: -RANK[x["severity"]])
    v = vetoes(obs.get("images", []))
    worst = max((RANK[x["severity"]] for x in findings), default=0)
    status = {0: "normal", 1: "warning", 2: "critical"}[worst]
    top = max(proposals, key=lambda p: p["confidence"]) if proposals else None
    return AgentReport(
        agent="security", status=status,
        findings={"findings": findings, "vetoes": v, "proposals": proposals,
                  "counts": dict(Counter(x["severity"] for x in findings)), "errors": obs.get("errors", {})},
        proposed_action={"action": top["action"], "params": top["params"]} if top else None,
        confidence=top["confidence"] if top else (0.6 if obs.get("errors") else 1.0))


# ===================== collection (read-only) =====================

_POSTURE: dict = {"at": 0.0, "data": None}
POSTURE_TTL_SECONDS = 600


def collect_posture() -> dict:
    import boto3
    ec2 = boto3.client("ec2", region_name=settings.aws_region)
    groups = [{"name": g["GroupName"], "id": g["GroupId"], "rules": [
        {"protocol": p.get("IpProtocol"), "from": p.get("FromPort"), "to": p.get("ToPort"),
         "cidrs": [x["CidrIp"] for x in p.get("IpRanges", [])] + [x["CidrIpv6"] for x in p.get("Ipv6Ranges", [])]}
        for p in g["IpPermissions"]]} for g in ec2.describe_security_groups()["SecurityGroups"]]

    iam = boto3.client("iam")

    def managed(arn):
        pol = iam.get_policy(PolicyArn=arn)["Policy"]
        return iam.get_policy_version(PolicyArn=arn, VersionId=pol["DefaultVersionId"])["PolicyVersion"]["Document"]

    principals = []
    role = "capstone-ec2-role"
    pols = [{"name": n, "document": iam.get_role_policy(RoleName=role, PolicyName=n)["PolicyDocument"]}
            for n in iam.list_role_policies(RoleName=role)["PolicyNames"]]
    pols += [{"name": p["PolicyName"], "document": managed(p["PolicyArn"])}
             for p in iam.list_attached_role_policies(RoleName=role)["AttachedPolicies"]]
    principals.append({"type": "role", "name": role, "policies": pols})
    for u in iam.list_users()["Users"]:
        n = u["UserName"]
        pols = [{"name": p, "document": iam.get_user_policy(UserName=n, PolicyName=p)["PolicyDocument"]}
                for p in iam.list_user_policies(UserName=n)["PolicyNames"]]
        pols += [{"name": p["PolicyName"], "document": managed(p["PolicyArn"])}
                 for p in iam.list_attached_user_policies(UserName=n)["AttachedPolicies"]]
        for g in iam.list_groups_for_user(UserName=n)["Groups"]:
            pols += [{"name": f"group {g['GroupName']}: {p['PolicyName']}", "document": managed(p["PolicyArn"])}
                     for p in iam.list_attached_group_policies(GroupName=g["GroupName"])["AttachedPolicies"]]
        principals.append({"type": "user", "name": n, "policies": pols})

    s3 = boto3.client("s3", region_name=settings.aws_region)
    account = boto3.client("sts").get_caller_identity()["Account"]
    try:
        acct_block = boto3.client("s3control", region_name=settings.aws_region).get_public_access_block(
            AccountId=account)["PublicAccessBlockConfiguration"]
    except Exception as e:
        if "NoSuchPublicAccessBlockConfiguration" not in str(e):      # "not configured" is a finding, not an error
            raise
        acct_block = None
    buckets = []
    for b in s3.list_buckets()["Buckets"]:
        n = b["Name"]
        entry = {"name": n}
        try:
            entry["block"] = s3.get_public_access_block(Bucket=n)["PublicAccessBlockConfiguration"]
        except Exception as e:
            if "NoSuchPublicAccessBlockConfiguration" not in str(e):
                raise
            entry["block"] = None
        try:
            entry["policy_public"] = s3.get_bucket_policy_status(Bucket=n)["PolicyStatus"]["IsPublic"]
        except Exception as e:
            if "NoSuchBucketPolicy" not in str(e):
                raise
            entry["policy_public"] = False                           # no policy = not public by policy
        entry["public_acl_grants"] = [g["Grantee"]["URI"] for g in s3.get_bucket_acl(Bucket=n)["Grants"]
                                      if "AllUsers" in g["Grantee"].get("URI", "")
                                      or "AuthenticatedUsers" in g["Grantee"].get("URI", "")]
        buckets.append(entry)
    return {"security_groups": groups, "iam": {"principals": principals},
            "s3": {"account_block": acct_block, "buckets": buckets}}


def collect_pods() -> list[dict]:
    from core.metrics import core_api
    out = []
    for ns in OWN_NAMESPACES:
        for p in core_api().list_namespaced_pod(ns).items:
            if p.status.phase not in ("Running", "Pending"):
                continue
            psc = p.spec.security_context
            owner = (p.metadata.owner_references or [None])[0]
            name = p.metadata.name
            if owner is not None and owner.kind == "ReplicaSet":
                name = owner.name.rsplit("-", 1)[0]                  # Deployment name
            elif owner is not None:
                name = owner.name
            containers = []
            for c in p.spec.containers:
                sc = c.security_context
                containers.append({
                    "name": c.name,
                    "limits": dict((c.resources.limits or {}) if c.resources else {}),
                    "security": {
                        "privileged": bool(sc and sc.privileged),
                        "run_as_non_root": bool((sc and sc.run_as_non_root) or (psc and psc.run_as_non_root)),
                        "run_as_user": (sc and sc.run_as_user) or (psc and psc.run_as_user),
                    }})
            out.append({"namespace": ns, "name": p.metadata.name, "owner": name, "containers": containers,
                        "host_network": bool(p.spec.host_network), "host_pid": bool(p.spec.host_pid)})
    return out


def collect_brute_force() -> dict:
    from core.metrics import LOGIN_FAILURES, core_api, prom_vector
    ns = settings.k8s_namespace
    rate = {m.get("source_ip", "?"): v for m, v in prom_vector(LOGIN_FAILURES)}
    inc = {m.get("source_ip", "?"): v for m, v in prom_vector(
        f'sum by (source_ip) (increase(login_failures_total{{namespace="{ns}"}}[{BF_WINDOW_MINUTES}m]))')}
    suspects = {ip for ip, v in rate.items() if (v or 0) >= settings.th_login_fail_rate[0]}
    suspects |= {ip for ip, v in inc.items() if (v or 0) >= BF_CONFIRM_FAILURES}
    counts, pods = {}, []
    if suspects:                                   # exact counts only when there is something to confirm
        since = datetime.now(timezone.utc) - timedelta(minutes=BF_WINDOW_MINUTES)
        for p in core_api().list_namespaced_pod(ns, label_selector=f"app={settings.k8s_deployment}").items:
            if p.status.phase != "Running":
                continue
            pods.append(p.metadata.name)
            text = core_api().read_namespaced_pod_log(p.metadata.name, ns, since_seconds=BF_WINDOW_MINUTES * 60)
            for line in text.splitlines():
                if '"event": "login"' not in line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("source_ip") not in suspects or datetime.fromisoformat(e["time"]) < since:
                    continue
                c = counts.setdefault(e["source_ip"], {"failures": 0, "successes": 0})
                c["successes" if e.get("success") else "failures"] += 1
    return {"prom_rate": rate, "prom_increase": inc, "log_counts": counts, "log_pods": pods}


def trivy_scan(ref: str, cache_key: str, max_age_hours: float = 24.0) -> dict:
    """Trivy JSON for an image, cached on disk by digest (a digest never changes)."""
    TRIVY_CACHE.mkdir(parents=True, exist_ok=True)
    path = TRIVY_CACHE / f"{cache_key.replace(':', '_').replace('/', '_')}.json"
    if path.exists() and (cache_key.startswith("sha256") or time.time() - path.stat().st_mtime < max_age_hours * 3600):
        return json.loads(path.read_text())
    res = subprocess.run(["docker", "run", "--rm", "-v", "trivy-db:/root/.cache", TRIVY_IMAGE, "image", "--quiet",
                          "--format", "json", "--scanners", "vuln", ref], capture_output=True, text=True, timeout=900)
    if res.returncode != 0:
        raise RuntimeError(f"trivy exit {res.returncode}: {res.stderr[-300:]}")
    path.write_text(res.stdout)
    return json.loads(res.stdout)


def collect_images(scan: bool = True) -> list[dict]:
    """The running web image (by digest) and the previous revision's image (the rollback target)."""
    from core.metrics import core_api
    from kubernetes import client
    ns, dep = settings.k8s_namespace, settings.k8s_deployment
    images = []
    for p in core_api().list_namespaced_pod(ns, label_selector=f"app={dep}").items:
        for cs in p.status.container_statuses or []:
            if cs.image_id and "@sha256:" in cs.image_id and not any(i.get("digest") == cs.image_id.split("@")[1]
                                                                       for i in images):
                images.append({"role": "current", "ref": cs.image, "pull": cs.image_id.replace("docker.io/", ""),
                               "digest": cs.image_id.split("@")[1]})
    rev = "deployment.kubernetes.io/revision"
    sets = [rs for rs in client.AppsV1Api().list_namespaced_replica_set(ns, label_selector=f"app={dep}").items
            if any(o.kind == "Deployment" and o.name == dep for o in rs.metadata.owner_references or [])]
    sets.sort(key=lambda rs: int(rs.metadata.annotations.get(rev, 0)), reverse=True)
    if len(sets) >= 2:
        current_img = sets[0].spec.template.spec.containers[0].image
        prev_img = sets[1].spec.template.spec.containers[0].image
        if prev_img != current_img:
            images.append({"role": "previous", "ref": prev_img, "pull": prev_img, "digest": None})
        elif images:                                   # same tag as now: same verdict
            images.append({**images[0], "role": "previous"})
    if scan:
        for img in images:
            try:
                img["summary"] = trivy_verdict(trivy_scan(img["pull"], img["digest"] or img["pull"]))
            except Exception as e:
                img["summary"], img["error"] = None, f"{type(e).__name__}: {e}"
    return images


def collect(scan_images: bool = True) -> dict:
    obs, errors = {}, {}
    try:
        if _POSTURE["data"] is None or time.time() - _POSTURE["at"] > POSTURE_TTL_SECONDS:
            _POSTURE.update(data=collect_posture(), at=time.time())
        obs.update(_POSTURE["data"])
    except Exception as e:
        errors["aws_posture"] = f"{type(e).__name__}: {e}"
    for key, fn in (("pods", collect_pods), ("brute_force", collect_brute_force),
                    ("images", lambda: collect_images(scan_images))):
        try:
            obs[key] = fn()
        except Exception as e:
            errors[key] = f"{type(e).__name__}: {e}"
    obs["errors"] = errors
    return obs


def run(obs: dict | None = None) -> AgentReport:
    return evaluate(obs if obs is not None else collect())


if __name__ == "__main__":
    r = run()
    print(f"security  {r.status}  counts={r.findings['counts']}  proposed={r.proposed_action}")
    for x in r.findings["findings"]:
        print(f"    {x['severity']:8} {x['kind']:30} {x['message']}")
    for v in r.findings["vetoes"]:
        print(f"    VETO {v['rule']} blocks {v['blocks']} -> {v['instead']}: {v['reason']}")
    if r.findings["errors"]:
        print("    errors:", r.findings["errors"])
