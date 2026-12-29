from fastapi.testclient import TestClient

from unknownplayer.api import create_app


def test_plan_api_and_isolation(tmp_path):
    app = create_app(tmp_path, run=False)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        assert c.get("/v1/state", headers={"host": "other.invalid"}).status_code in (
            400,
            403,
        )
        assert c.post("/v1/projects", json={}).status_code == 403
        c.headers.update({"X-Workbench": "local"})
        s = c.get("/v1/state").json()
        project = s["projects"][0]
        assert project["url"] == "https://example.invalid/"
        data = dict(
            project="pilot",
            players=s["players"][:2],
            title="两组",
            steps=4,
            project_revision=1,
        )
        assert c.post("/v1/plans/plan123/publish", json=data).status_code == 200
        assert c.post("/v1/plans/plan123/publish", json=data).status_code == 200
        assert (
            c.post("/v1/plans/plan123/publish", json={**data, "steps": 5}).status_code
            == 409
        )
        s = c.get("/v1/state").json()
        assert len(s["tasks"]) == 2
        key = s["tasks"][0]["id"]
        assert (
            c.post(f"/v1/tasks/{key}/control", json={"verb": "pause"}).json()["state"]
            == "paused"
        )
        assert c.get("/v1/reports/plan123").json()["total"] == 2
        assert c.get(f"/v1/frames/{key}/unknown.png").status_code == 404
        assert (
            c.post("/v1/projects", json={**project, "policy": "private"}).status_code
            == 200
        )
        assert c.post("/v1/plans/other/publish", json=data).status_code == 409
        assert (
            c.post(
                "/v1/players/parse",
                json={"project": "pilot", "description": "隔离测试"},
            ).status_code
            == 409
        )


def test_no_local_pilot_requires_explicit_approval(tmp_path, sample_project):
    sample_project.unlink()
    with TestClient(
        create_app(tmp_path, run=False),
        base_url="http://127.0.0.1",
        headers={"X-Workbench": "local"},
    ) as c:
        state = c.get("/v1/state").json()
        assert state["projects"][0]["policy"] == "private"
        assert not state["projects"][0]["safe"]
        assert (
            c.post(
                "/v1/plans/demo/publish",
                json=dict(
                    project="pilot", players=state["players"][:1], title="未配置"
                ),
            ).status_code
            == 409
        )


def test_advertised_unlimited_time_publishes_without_a_deadline(tmp_path):
    with TestClient(
        create_app(tmp_path, run=False),
        base_url="http://127.0.0.1",
        headers={"X-Workbench": "local"},
    ) as c:
        state = c.get("/v1/state").json()
        assert state.get("supports_unlimited_time") is True
        plan = {
            "title": "不限时",
            "project": "pilot",
            "players": state["players"][:1],
            "unlimited_time": True,
            "steps": None,
        }
        c.post("/v1/plans/unlimited/publish", json=plan).raise_for_status()
        saved = c.get("/v1/state").json()
        assert saved["plans"][0]["unlimited_time"] is True
        assert saved["tasks"][0]["minutes"] is None
        assert saved["tasks"][0]["max_steps"] is None


def test_report_markdown_is_local_and_does_not_export_secrets(tmp_path):
    with TestClient(
        create_app(tmp_path, run=False),
        base_url="http://127.0.0.1",
        headers={"X-Workbench": "local"},
    ) as c:
        data = c.get("/v1/state").json()
        plan = dict(title="体验报告", project="pilot", players=data["players"][:2])
        c.post("/v1/plans/pilot-test/publish", json=plan).raise_for_status()
        result = c.get("/v1/export/pilot-test")
        assert result.status_code == 200
        assert (
            "AI 模拟" in result.text
            and "0/2" in result.text
            and "http://" not in result.text
        )
        assert c.get("/v1/export/missing").status_code == 404
