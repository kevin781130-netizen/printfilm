"""Match dynamic client URLs in actual router order without dispatching any job."""
import pytest
from starlette.routing import Match

from app.main import app


@pytest.mark.parametrize("method,path", [
    ("GET", "/admin/stats"),
    ("GET", "/admin/tasks/1/events"),
    ("GET", "/admin/settings/wallet-migration/backup"),
    ("GET", "/admin/teams"),
    *(("GET", "/admin/teams/1" + suffix) for suffix in ("", "/members", "/usage-events", "/wallet-ledger")),
    ("PATCH", "/admin/teams/1/budget"),
    ("PATCH", "/admin/teams/1/members/2/budget"),
    *(("POST", f"/admin/marketplace/{kind}/1/review") for kind in ("works", "recruits", "series", "rights")),
    ("POST", "/admin/marketplace/reports/1/resolve"),
    ("POST", "/admin/marketplace/block/work/1"),
    *(("POST", "/marketplace/" + suffix) for suffix in (
        "works/1/submit", "recruits/1/submit", "works/1/listing", "recruits/1/close",
        "assets/1/retry", "notifications/1/read")),
    ("GET", "/tasks/generations"),
    ("GET", "/tasks/generations/1"),
    ("GET", "/tools/runs/1"),
    ("GET", "/capabilities/runtime-status"),
    ("GET", "/printfilm-studio/projects/1/media/assets/2"),
    ("POST", "/printfilm-studio/projects/1/media/source"),
    ("GET", "/printfilm-studio/agent/sessions/demo/runs/run/events"),
    ("POST", "/printfilm-studio/agent/sessions/demo/stream"),
    ("GET", "/printfilm-studio/projects/1/production/status"),
    *(("GET", "/printfilm-studio/projects/1/production/shots/demo/" + suffix)
      for suffix in ("task", "retry-eligibility")),
    *(("POST", "/printfilm-studio/projects/1/production/shots/demo/" + suffix)
      for suffix in ("video", "retry", "cancel")),
])
def test_dynamic_route(method, path):
    scope = {"type": "http", "method": method, "path": "/api" + path}
    route = next((r for r in app.routes if r.matches(scope)[0] == Match.FULL), None)
    assert route is not None and method in route.methods
    assert "retired" not in route.name
