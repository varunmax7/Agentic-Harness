"""The Ops Console API, end to end (implementation.md §P10.1/§9.14.2).

Oracle mode throughout, same reason as `test_graph_e2e.py`: what's under test is the API's
wiring to the real `Runner` (the background worker, the recovery sweep, approvals, halt),
not model quality. `TestClient` runs the app's lifespan (so the worker starts and the recovery
sweep executes) and drives requests synchronously; the graph itself still runs on the worker's
own threads, so each assertion polls `GET /api/runs/{thread_id}` for the state it needs.
"""

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from roc.api.app import create_app

pytestmark = pytest.mark.integration

POLL_TIMEOUT_S = 20.0
POLL_INTERVAL_S = 0.1


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("ROC_LLM_MODE", "oracle")
    monkeypatch.setenv("ROC_VAR_DIR", str(tmp_path))
    with TestClient(create_app(var_dir=tmp_path)) as c:
        yield c


def _wait_for_status(client: Any, thread_id: str, *statuses: str) -> dict[str, Any]:
    """Polls `GET /api/runs/{thread_id}` until it reaches one of `statuses`. A 404 is not a
    failure here: the worker's background thread may not have inserted the `runs` row yet
    by the time this fires its first poll, so it is treated the same as "not there yet"."""
    deadline = time.monotonic() + POLL_TIMEOUT_S
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/runs/{thread_id}")
        if resp.status_code == 200:
            last = resp.json()
            if last["status"] in statuses:
                return last
        time.sleep(POLL_INTERVAL_S)
    raise AssertionError(f"{thread_id} never reached {statuses}, last saw {last.get('status')}")


def test_health(client: Any) -> None:
    assert client.get("/api/health").json() == {"status": "ok"}


def test_config_exposes_the_phoenix_project_and_ui_url(client: Any) -> None:
    body = client.get("/api/config").json()
    assert body["project"]
    assert body["phoenix_ui_url"].endswith("/projects")
    assert "/v1/traces" not in body["phoenix_ui_url"]


def test_scenarios_lists_known_ids(client: Any) -> None:
    ids = {s["id"] for s in client.get("/api/scenarios").json()}
    assert "S01" in ids
    assert "X01" in ids


def test_start_run_resolves_with_auto_approver(client: Any) -> None:
    started = client.post("/api/runs", json={"scenario_id": "S01", "approver": "auto"})
    assert started.status_code == 200
    body = started.json()
    assert body["thread_id"] and body["run_id"]

    final = _wait_for_status(client, body["thread_id"], "RESOLVED", "ESCALATED", "FAILED")
    assert final["status"] == "RESOLVED"
    assert final["diagnosis"] is not None
    assert final["report"] is not None

    listed = client.get("/api/runs").json()
    assert any(r["thread_id"] == body["thread_id"] for r in listed)
    filtered = client.get("/api/runs", params={"status": "RESOLVED"}).json()
    assert any(r["thread_id"] == body["thread_id"] for r in filtered)

    report_resp = client.get(f"/api/reports/{final['incident_id']}")
    assert report_resp.status_code == 200
    assert final["incident_id"] in report_resp.text


def test_get_run_404_for_unknown_thread(client: Any) -> None:
    assert client.get("/api/runs/thr-does-not-exist").status_code == 404


def test_resume_404_for_unknown_thread(client: Any) -> None:
    assert client.post("/api/runs/thr-does-not-exist/resume").status_code == 404


def test_report_404_for_unknown_incident(client: Any) -> None:
    assert client.get("/api/reports/INC-does-not-exist").status_code == 404


def test_human_approval_flow(client: Any) -> None:
    started = client.post("/api/runs", json={"scenario_id": "S01", "approver": "human"})
    thread_id = started.json()["thread_id"]

    _wait_for_status(client, thread_id, "AWAITING_APPROVAL")

    pending = client.get("/api/approvals", params={"status": "pending"}).json()
    mine = next(a for a in pending if a["thread_id"] == thread_id)

    decided = client.post(
        f"/api/approvals/{mine['approval_id']}",
        json={"decision": "approved", "approver": "console-test", "comment": "looks right"},
    )
    assert decided.status_code == 200
    assert decided.json() == {"accepted": True}

    final = _wait_for_status(client, thread_id, "RESOLVED", "ESCALATED", "FAILED")
    assert final["status"] == "RESOLVED"

    decided_approvals = client.get("/api/approvals", params={"status": "approved"}).json()
    assert any(a["approval_id"] == mine["approval_id"] for a in decided_approvals)


def test_approve_404_for_unknown_approval(client: Any) -> None:
    resp = client.post(
        "/api/approvals/APR-does-not-exist",
        json={"decision": "approved", "approver": "console-test"},
    )
    assert resp.status_code == 404


def test_halt_switch(client: Any) -> None:
    assert client.get("/api/admin/halt").json() == {"on": False, "reason": None, "since": None}

    missing_reason = client.put("/api/admin/halt", json={"on": True})
    assert missing_reason.status_code == 422

    halted = client.put("/api/admin/halt", json={"on": True, "reason": "console test"})
    assert halted.status_code == 200
    body = halted.json()
    assert body["on"] is True
    assert body["reason"] == "console test"

    assert client.get("/api/admin/halt").json()["on"] is True

    unhalted = client.put("/api/admin/halt", json={"on": False})
    assert unhalted.json() == {"on": False, "reason": None, "since": None}


def test_run_events_stream_sees_the_audit_trail(client: Any) -> None:
    started = client.post("/api/runs", json={"scenario_id": "S01", "approver": "auto"})
    thread_id = started.json()["thread_id"]
    _wait_for_status(client, thread_id, "RESOLVED", "ESCALATED", "FAILED")

    with client.stream("GET", f"/api/runs/{thread_id}/events") as resp:
        assert resp.status_code == 200
        data_lines: list[str] = []
        for line in resp.iter_lines():
            if line.startswith("data: "):
                data_lines.append(line)
            if len(data_lines) >= 20:
                break
    assert any("tool_called" in line for line in data_lines)
    assert any('"trace_id"' in line for line in data_lines)


@pytest.mark.crash
def test_startup_sweeps_a_run_left_running_by_a_crash(tmp_path: Path) -> None:
    """§P10.1's recovery sweep: a run neither terminal nor `AWAITING_APPROVAL` in the `runs`
    table is resumed automatically on startup — the server-restart analogue of `make
    test-crash`'s CR2 (dies at the entry of `execute`, with a real checkpoint already on disk
    and `runs.status` stuck at `RUNNING`). We reuse that exact crash point via a real
    subprocess (so the process really dies, the way a server restart would find it) and then
    just start the app against the same `var_dir` — no `roc resume` call at all."""
    import os
    import re
    import subprocess

    env = {
        **os.environ,
        "ROC_VAR_DIR": str(tmp_path),
        "ROC_LLM_MODE": "oracle",
        "ROC_CRASH_AT": "CR2",
    }
    proc = subprocess.run(
        ["uv", "run", "roc", "run", "--scenario", "S01", "--approver", "auto"],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 137, proc.stdout + proc.stderr
    match = re.search(r"thread_id=(\S+)", proc.stdout)
    assert match, f"the run must print its thread id before it can crash:\n{proc.stdout}"
    thread_id = match.group(1)

    with TestClient(create_app(var_dir=tmp_path)) as client:
        final = _wait_for_status(client, thread_id, "RESOLVED", "ESCALATED", "FAILED")
    assert final["status"] == "RESOLVED"


def test_serves_the_console_spa_and_its_assets_when_dist_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§P10.5: `console/dist`'s `index.html` answers both `/` and any client-side route (a
    hard refresh on `/incidents/<id>` must not 404), while a real file under `assets/` is
    served as itself — and `/api/*` is never shadowed by the SPA catch-all."""
    import roc.api.app as app_module

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>console shell</html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log('hi')", encoding="utf-8")
    monkeypatch.setattr(app_module, "CONSOLE_DIST", dist)

    with TestClient(app_module.create_app(var_dir=tmp_path)) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert "console shell" in root.text

        spa_route = client.get("/incidents/thr-does-not-exist")
        assert spa_route.status_code == 200
        assert "console shell" in spa_route.text

        asset = client.get("/assets/app.js")
        assert asset.status_code == 200
        assert "console.log" in asset.text

        assert client.get("/api/health").json() == {"status": "ok"}


def test_api_only_when_console_dist_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fresh clone before `make console-build` has no `console/dist` — `roc serve` must
    still answer `/api/*` and simply not register the SPA catch-all (no 500s, no crash)."""
    import roc.api.app as app_module

    monkeypatch.setattr(app_module, "CONSOLE_DIST", tmp_path / "no-such-dist")

    with TestClient(app_module.create_app(var_dir=tmp_path)) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/").status_code == 404


# ------------------------------------------------------------------ auth (ADR 0010)


def _as(principal: Any) -> Any:
    """A `principal_resolver` that signs every request in as `principal`.

    The real resolver verifies a Supabase JWT against the project's JWKS, which needs a
    project and a network call. This overrides the one seam `principal_from_request` exposes,
    so the authorised and refused paths are testable offline.
    """
    return lambda _request: principal


def _authed_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, principal: Any) -> Any:
    monkeypatch.setenv("ROC_LLM_MODE", "oracle")
    monkeypatch.setenv("ROC_VAR_DIR", str(tmp_path))
    monkeypatch.setenv("ROC_AUTH", "supabase")
    monkeypatch.setenv("ROC_SUPABASE_URL", "https://example.supabase.co")
    app = create_app(var_dir=tmp_path)
    app.state.principal_resolver = _as(principal)
    return TestClient(app)


def test_a_viewer_can_read_but_not_approve_or_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two levels of ADR 0010: reading an incident and approving a write are different
    acts, and only the second needs the allowlist."""
    from roc.api.auth import Principal

    viewer = Principal(subject="u1", email="watcher@example.com", is_approver=False)
    with _authed_client(tmp_path, monkeypatch, viewer) as client:
        assert client.get("/api/runs").status_code == 200
        assert client.get("/api/admin/halt").status_code == 200

        refused = client.put("/api/admin/halt", json={"on": True, "reason": "nope"})
        assert refused.status_code == 403
        assert "not an approver" in refused.json()["detail"]
        assert client.get("/api/admin/halt").json()["on"] is False, "the refusal changed nothing"

        decision = client.post(
            "/api/approvals/APR-does-not-exist",
            json={"decision": "approved", "approver": "watcher@example.com"},
        )
        assert decision.status_code == 403, "authorisation is checked before the 404"


def test_an_approver_can_set_and_clear_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from roc.api.auth import Principal

    approver = Principal(subject="u2", email="oncall@example.com", is_approver=True)
    with _authed_client(tmp_path, monkeypatch, approver) as client:
        on = client.put("/api/admin/halt", json={"on": True, "reason": "testing I13"})
        assert on.status_code == 200
        assert on.json()["on"] is True
        off = client.put("/api/admin/halt", json={"on": False})
        assert off.status_code == 200
        assert off.json()["on"] is False


def test_an_approval_cannot_be_recorded_under_someone_elses_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The audit chain must name the authenticated account. A body claiming a different
    approver is refused rather than silently rewritten, so the attempt is visible."""
    from roc.api.auth import Principal

    approver = Principal(subject="u3", email="oncall@example.com", is_approver=True)
    with _authed_client(tmp_path, monkeypatch, approver) as client:
        impersonated = client.post(
            "/api/approvals/APR-whatever",
            json={"decision": "approved", "approver": "someone.else@example.com"},
        )
        assert impersonated.status_code == 403
        assert "while signed in as" in impersonated.json()["detail"]


def test_missing_token_is_401_when_auth_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No `principal_resolver` override here: the real dependency runs and finds no token."""
    monkeypatch.setenv("ROC_LLM_MODE", "oracle")
    monkeypatch.setenv("ROC_VAR_DIR", str(tmp_path))
    monkeypatch.setenv("ROC_AUTH", "supabase")
    monkeypatch.setenv("ROC_SUPABASE_URL", "https://example.supabase.co")
    with TestClient(create_app(var_dir=tmp_path)) as client:
        assert client.get("/api/runs").status_code == 401
        assert client.get("/api/health").status_code == 200, "health must stay probe-able"


def test_auth_off_keeps_the_local_single_operator_behaviour(client: Any) -> None:
    """The `v1.0` shape, unchanged: loopback with no Supabase project needs no token, and the
    body still supplies the approver name because there is no identity to take it from."""
    assert client.get("/api/runs").status_code == 200
    assert client.put("/api/admin/halt", json={"on": True, "reason": "local"}).status_code == 200
    assert client.put("/api/admin/halt", json={"on": False}).status_code == 200


def test_refuses_to_serve_in_the_open_without_auth() -> None:
    from roc.api.auth import AuthNotConfigured, require_auth_for_bind
    from roc.settings import RocSettings

    open_bind = RocSettings(auth="auto", supabase_url=None)
    require_auth_for_bind("127.0.0.1", open_bind)  # loopback is fine with no auth
    require_auth_for_bind("localhost", open_bind)
    with pytest.raises(AuthNotConfigured, match="refusing to serve"):
        require_auth_for_bind("0.0.0.0", open_bind)

    configured = RocSettings(auth="auto", supabase_url="https://example.supabase.co")
    require_auth_for_bind("0.0.0.0", configured)  # with auth, a public bind is allowed
