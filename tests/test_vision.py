"""Limited-vision contracts exercised with synthetic frames and scripted decisions."""

import json

import pytest
from fastapi.testclient import TestClient

from unknownplayer.api import create_app
from unknownplayer.schema import TEMPLATES, ExecutionSettings, Plan
from unknownplayer.store import Conflict, Store


def plan(**options):
    return Plan(
        **dict(
            {"project": "pilot", "players": TEMPLATES[:1], "title": "试卡"}, **options
        )
    )


def test_old_signature_and_new_vision_are_independent(tmp_path):
    db = Store(tmp_path)
    request = plan()
    assert "vision_policy" not in request.model_dump()
    assert "allow_look" not in request.model_dump()
    base = db.publish(request, "old")
    assert base["vision_policy"] == "full" and not base["allow_look"]
    assert db.tasks()[0]["required"] == ["web"]
    assert db.publish(request, "old") == base
    with pytest.raises(Conflict):
        db.publish(plan(vision_policy="limited-v1"), "old")


@pytest.mark.parametrize("behavior", ["classic", "feedback-v1"])
def test_one_task_each_frozen_independent_vision_no_automatic_groups(
    tmp_path, behavior
):
    with TestClient(
        create_app(tmp_path, run=False),
        base_url="http://127.0.0.1",
        headers={"X-Workbench": "local"},
    ) as client:
        body = plan(player_policy=behavior).model_dump()
        body["players"] = [{**TEMPLATES[0], "id": f"p{i}"} for i in range(10)]
        body["vision_policy"] = "limited-v1"
        response = client.post("/v1/plans/trial/publish", json=body)
        assert response.status_code == 200, response.text
        assert response.json()["allow_look"] is True
        assert (
            client.post("/v1/plans/trial/publish", json=body).json() == response.json()
        )
        state = client.get("/v1/state").json()
        assert state["supports_vision_policy"]
        assert len(state["plans"]) == 1 and len(state["tasks"]) == 10
        for task in state["tasks"]:
            assert task["player_policy"] == behavior
            assert task["vision_policy"] == "limited-v1" and task["allow_look"]
            assert "limited-v1" in task["required"]
        assert "vision_seed" not in json.dumps(state)
        assert (
            client.post(
                "/v1/plans/error/publish", json={**body, "vision_policy": "typo"}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/v1/plans/no/publish",
                json={**body, "vision_policy": "full", "allow_look": True},
            ).status_code
            == 422
        )
    db = Store(tmp_path)
    assert len({t["vision_seed"] for t in db.tasks()}) == 10
    assert db.claim("old", {"web"}) is None
    old = db.claim("first-generation", {"web", "limited-v1"})
    if behavior == "feedback-v1":
        assert old is None
        current = db.claim("current", {"web", "limited-v1", "personal-feedback-v1"})
        assert current["feedback_source"] == "personal-feedback-v1"
        assert current["allow_look"]
    else:
        assert old["allow_look"] and not old.get("feedback_source")


def test_explicit_research_group_and_disable_only_new_limited_dispatch(tmp_path):
    db = Store(tmp_path)
    b = db.publish(plan(vision_policy="limited-v1", allow_look=False), "b")
    db.set_settings(ExecutionSettings(limited_vision_enabled=False))
    with pytest.raises(Conflict):
        db.publish(plan(vision_policy="limited-v1"), "c")
    a = db.publish(plan(), "a")
    assert db.claim("new", {"web", "limited-v1"})["plan"] == a["id"]
    assert db.claim("other", {"web", "limited-v1"}) is None
    db.set_settings(ExecutionSettings(limited_vision_enabled=True))
    t = db.claim("other", {"web", "limited-v1", "personal-feedback-v1"})
    assert t["plan"] == b["id"] and not t["allow_look"]


def test_each_limited_version_needs_a_device_that_declares_it(tmp_path):
    db = Store(tmp_path)
    p = db.publish(plan(vision_policy="limited-v2"), "p")
    assert p["allow_look"]
    both = {"web", "personal-feedback-v1"}
    assert db.claim("older", {*both, "limited-v1"}) is None
    task = db.claim("newer", {*both, "limited-v2"})
    assert task["vision_policy"] == "limited-v2" and "limited-v1" not in task["required"]
    db.set_settings(ExecutionSettings(limited_vision_enabled=False))
    with pytest.raises(Conflict):
        db.publish(plan(vision_policy="limited-v2"), "q")


@pytest.mark.parametrize("old_feedback", [False, True])
def test_continuation_inherits_view_and_personal_evidence_but_not_old_focus(
    tmp_path, old_feedback
):
    import asyncio

    from test_vision_runtime import Screen, Script, use_old_feedback

    from unknownplayer.worker import Worker

    db = Store(tmp_path)
    db.publish(plan(id="parent", steps=1, vision_policy="limited-v1"), "first")
    if old_feedback:
        use_old_feedback(db)
    asyncio.run(
        Worker(db, Script([dict(kind="look", x=0, y=0)]), adapter=Screen).tick()
    )
    parent = db.tasks("parent")[0]
    state = tmp_path / "sessions"
    state.mkdir(exist_ok=True)
    (state / (parent["id"] + ".json")).write_text(
        '{"origins":[{"origin":"https://example.invalid"}]}'
    )
    for overrides in ({"vision_policy": "full"}, {"allow_look": False}):
        with pytest.raises(Conflict):
            db.publish(plan(source="parent", **overrides), "conflict")
    db.publish(plan(id="next", source="parent"), "continue")
    child = db.tasks("next")[0]
    assert child.get("feedback_source") == parent.get("feedback_source")
    assert ("personal-feedback-v1" in child["required"]) is not old_feedback
    assert child["vision_policy"] == "limited-v1" and child["allow_look"]
    name = parent["events"][0]["vision"]["file"]
    assert (tmp_path / "frames" / child["id"] / name).read_bytes() == (
        tmp_path / "frames" / parent["id"] / name
    ).read_bytes()
    assert (
        child["vision_seed"] != parent["vision_seed"]
        and child["memory"] == parent["memory"]
    )
    assert not child.get("decision_view")
    from unknownplayer.gateway import Unavailable

    class ScreenOnce(Screen):
        async def frame(self, observe=True):
            if self.checkpoints:
                raise Unavailable("device", "end of controlled check")
            return await super().frame(observe)

    model = Script([dict(kind="wait")])
    asyncio.run(Worker(db, model, adapter=ScreenOnce).tick())
    assert "x" not in model.contexts[0]["recent"][-1]
    after = db.get(child["id"])
    assert after["events"][-1]["vision"]["regions"][0][:2] != [0, 0]
    assert after["events"][0] == parent["events"][0]


def test_view_states_and_report_never_substitute_before_for_missing_personal_view(
    tmp_path,
):
    from test_vision_runtime import run

    t, _, _ = run(tmp_path, [dict(kind="click")])
    db = Store(tmp_path)
    e = t["events"][0]
    image = tmp_path / "frames" / t["id"] / e["vision"]["file"]
    assert image.is_file()
    db.publish(plan(), "second")
    with TestClient(
        create_app(tmp_path, run=False),
        base_url="http://127.0.0.1",
        headers={"X-Workbench": "local"},
    ) as client:

        def row():
            return client.get("/v1/reports/" + t["plan"]).json()["tasks"][0]

        assert row()["events"][0]["view_status"] == "ready"
        image.write_bytes(image.with_name(e["before"]).read_bytes())
        assert row()["events"][0]["view_status"] == "missing"
        assert client.get(f"/v1/frames/{t['id']}/{image.name}").status_code == 404
        image.unlink()
        assert row()["events"][0]["view_status"] == "missing"
        assert not row()["report"]["scores"]
        assert client.get(f"/v1/frames/{t['id']}/{image.name}").status_code == 404
        assert client.get(f"/v1/frames/{t['id']}/{e['before']}").status_code == 200
        t.update(runner="paired", state="running")
        with db.tx():
            db.put("task", t)
        assert row()["events"][0]["view_status"] == "pending"
        full = db.tasks()[1]
        assert (
            next(
                a
                for a in client.get("/v1/state").json()["tasks"]
                if a["id"] == full["id"]
            )["view_status"]
            == "disabled"
        )


def test_first_click_groups_use_one_actual_click_per_completed_trajectory(tmp_path):
    from copy import deepcopy

    from test_vision_runtime import run

    from unknownplayer.analysis import comparison

    t, _, _ = run(
        tmp_path,
        [
            dict(kind="click", label="受保护"),
            dict(kind="click", x=0, y=0),
            dict(kind="click"),
            dict(kind="look"),
        ],
    )
    inside, none, pending = (deepcopy(t) for _ in range(3))
    for i, row in enumerate((inside, none, pending)):
        row["player"]["id"] = row["id"] = f"comparison-{i}"
    inside["events"][0]["outside_clear"] = False
    none["events"] = []
    pending["state"] = "paused"
    groups = comparison([t, t, inside, none, pending])["first_clicks"]
    assert groups == dict(inside=1, outside=1, none=1, full=0, unknown=0)
    with TestClient(
        create_app(tmp_path, run=False),
        base_url="http://127.0.0.1",
        headers={"X-Workbench": "local"},
    ) as client:
        summary = client.get("/v1/reports/" + t["plan"]).json()
        assert summary["first_clicks"]["outside"] == 1
        export = client.get("/v1/export/" + t["plan"]).text
        assert "有限视野" in export and "再看 1 次" in export and "决策 4 次" in export
        assert "区外 1" in export and "落点未看清" in export
        assert "首次点按意图" in export and "受保护控件或站外操作" in export
        assert "拦截 1 次" in export and "相邻步骤" not in export
        assert t["vision_seed"] not in export and ".png" not in export


def test_stale_view_is_traceable_but_cannot_become_another_steps_evidence(tmp_path):
    from test_vision_runtime import Screen, run

    class Changed(Screen):
        calls = 0

        async def fresh(self, image, action):
            self.calls += 1
            return self.calls > 1

    t, screen, model = run(
        tmp_path, [dict(kind="click"), dict(kind="look")], steps=1, adapter=Changed
    )
    assert len(model.images) == 2 and not screen.sent
    assert t["events"][0]["kind"] == "look"
    with TestClient(
        create_app(tmp_path, run=False),
        base_url="http://127.0.0.1",
        headers={"X-Workbench": "local"},
    ) as client:
        r = client.get("/v1/reports/" + t["plan"]).json()["tasks"][0]
        assert r["segment"]["decisions"] == 1
        assert r["unused_views"][0]["vision"]["file"] == model.images[0][0]
        assert r["unused_views"][0]["view_status"] == "ready"
        assert r["events"][0]["vision"]["file"] == model.images[1][0]
        assert len(r["events"]) == 1 and not r["rejections"]
