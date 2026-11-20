"""The backend serves the built dashboard (in-cluster deployment): index.html for client routes, files from dist,
API routes unaffected, no path traversal out of dist."""
import importlib

from fastapi.testclient import TestClient


def make_app(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>dashboard</html>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    (dist / "favicon.svg").write_text("<svg/>")
    (tmp_path / "secret.txt").write_text("outside dist")
    monkeypatch.setenv("DASHBOARD_DIST", str(dist))
    from backend import main
    return TestClient(importlib.reload(main).app)


def test_dashboard_routes(tmp_path, monkeypatch):
    c = make_app(tmp_path, monkeypatch)
    assert "dashboard" in c.get("/").text
    assert "dashboard" in c.get("/decisions").text                 # client-side route -> index.html
    assert c.get("/assets/app.js").text == "console.log(1)"
    assert c.get("/favicon.svg").text == "<svg/>"
    assert "outside dist" not in c.get("/../secret.txt").text
    assert "outside dist" not in c.get("/%2e%2e/secret.txt").text
    assert c.get("/api/health").status_code == 200                  # API first
    assert c.get("/api/does-not-exist").status_code == 404           # not swallowed by the dashboard
    assert c.get("/api/passes").status_code == 401                   # still behind JWT
