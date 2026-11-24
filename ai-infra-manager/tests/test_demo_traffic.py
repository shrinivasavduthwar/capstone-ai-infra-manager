"""Demo test traffic (scripts/demo_traffic.sh + experiments/demo_traffic_locustfile.py) and the dashboard's read of it.
No cluster: the Kubernetes API is faked; the locustfile is checked as source (Locust is not installed locally)."""
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace as NS

from backend.stratus import test_traffic

ROOT = Path(__file__).resolve().parents[1]
LOCUSTFILE = (ROOT / "experiments" / "demo_traffic_locustfile.py").read_text()
SCRIPT = ROOT / "scripts" / "demo_traffic.sh"


def test_locustfile_never_sends_login_leak_or_faults():
    paths = set(re.findall(r'self\.client\.\w+\(f?"(/[a-z_]+)', LOCUSTFILE))
    assert paths == {"/work", "/io", "/payload"}
    for bad in ("/login", "/leak", "/crash", "/fill", "/oom"):
        assert f'"{bad}' not in LOCUSTFILE and f"'{bad}" not in LOCUSTFILE


def test_locustfile_caps_the_rate_at_60():
    assert "MAX_RPS = 60" in LOCUSTFILE
    assert 'RPS = max(1, min(MAX_RPS, int(os.getenv("DEMO_RPS", "30"))))' in LOCUSTFILE


def test_script_refuses_more_than_60_rps_before_touching_the_cluster():
    for rps in ("61", "500", "0", "abc"):
        r = subprocess.run(["bash", str(SCRIPT), "start", rps], capture_output=True, text=True,
                           env={"PATH": "/usr/bin:/bin"})            # no kubectl on this PATH: must exit first
        assert r.returncode == 2 and "RPS must be 1..60" in r.stderr, rps
    src = SCRIPT.read_text()
    assert "MAX_RPS=60" in src and "PIDFILE" in src and "STOP_AT" in src and "/login" in src  # only in the comment
    assert "kc -n $NS delete deploy $NAME" in src


def _api(dep=None, exc=None):
    def read(name, ns):
        assert (name, ns) == ("demo-traffic", "loadgen")
        if exc:
            raise exc
        return dep
    return NS(read_namespaced_deployment=read)


def test_dashboard_reads_running_test_traffic():
    dep = NS(status=NS(ready_replicas=1), spec=NS(replicas=1),
             metadata=NS(annotations={"capstone/demo-traffic-rps": "30"}))
    assert test_traffic.read(_api(dep)) == {"running": True, "rps": 30.0, "source": "Deployment loadgen/demo-traffic"}


def test_dashboard_reports_not_deployed_and_unreadable():
    assert test_traffic.read(_api(exc=NS_exc(404)))["source"] == "not deployed"
    r = test_traffic.read(_api(exc=NS_exc(403)))
    assert r["running"] is False and r["rps"] is None and r["source"].startswith("not readable")


class NS_exc(Exception):
    def __init__(self, status):
        super().__init__(status)
        self.status = status
