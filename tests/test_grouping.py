import asyncio
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from unknownplayer.api import create_app
from unknownplayer.grouping import Groupings, checked_groups
from unknownplayer.schema import TEMPLATES, Plan
from unknownplayer.store import Store
from unknownplayer.worker import Worker

GROUP = {"title": "召唤后教学推迟上阵", "members": [0, 1]}


def report(index):
    finding = {
        "event": 1,
        "title": ["刚抽到的角色不能用", "教学要求新英雄待命"][index],
        "severity": ["轻微不便", "明显摩擦"][index],
        "evidence": "抽取后引导直接开战，新英雄留在名册",
        "suggestion": "挑战前允许换人",
        "inference": "想尝试新阵容",
        "alternative": "部署教学可能稍后出现",
        "impact": "新手",
        "retest": "观察召唤后的选择",
    }
    return {"findings": [finding], "summary": "个人摘要", "scores": []}


def prepare(root, *, history=False, third=False):
    db = Store(root)
    plan = Plan(
        id="one", title="试验", project="pilot", players=TEMPLATES[: 3 if third else 2]
    )
    db.publish(plan, "one")
    with db.tx():
        if history:
            db.db.execute("DELETE FROM objects WHERE kind='grouping'")
        for index, task in enumerate(db.tasks("one")[:2]):
            folder = root / "frames" / task["id"]
            folder.mkdir(parents=True)
            for name in ("before", "after"):
                (folder / name).touch()
            event = {
                "id": "event",
                "seq": 1,
                "kind": "wait",
                "outcome": "observed",
                "before": "before",
                "after": "after",
                "label": "观察",
                "emotion": "期待",
                "observation": "待命",
                "diary": "不发送这段自述",
            }
            task.update(events=[event], phase="analysis")
            if history:
                task.pop("player_policy")
            elif third:
                task["review"] = {"text": [1], "frames": ["before", "after"]}
            if history or third:
                task.update(state="done", report=report(index))
            db.put("task", task)
    return db


def client(root):
    return TestClient(
        create_app(root, run=False),
        base_url="http://127.0.0.1",
        headers={"X-Workbench": "local"},
    )


def status(c):
    return c.get("/v1/state").json()["comparisons"]["one"]["grouping"]


def wait_for(c, expected):
    for _ in range(100):
        if status(c)["state"] == expected:
            return
        time.sleep(0.01)
    pytest.fail(status(c))


def test_history_manual_text_only_cache_and_evidence_changes(tmp_path, monkeypatch):
    db = prepare(tmp_path, history=True)
    after = tmp_path / "frames" / db.tasks()[1]["id"] / "after"
    db.db.close()
    calls = []

    async def cli(cmd, folder, input_data=b"", **kwargs):
        if "status" in cmd:
            return 0, "Logged in using ChatGPT"
        assert "-i" not in cmd
        calls.append(json.loads(input_data.decode().splitlines()[-1]))
        (Path(folder) / "answer.json").write_text(
            json.dumps({"groups": [GROUP]}), encoding="utf8"
        )
        return 0, "model: test"

    monkeypatch.setattr("unknownplayer.gateway.executable", lambda: "codex")
    monkeypatch.setattr("unknownplayer.gateway.execute", cli)
    with client(tmp_path) as c:
        paths = ["/v1/reports/one", "/v1/export/one"]
        originals = [c.get(path).content for path in paths]
        assert status(c)["state"] == "manual" and not calls
        assert c.post("/v1/reports/one/group").json()["state"] == "running"
        wait_for(c, "ready")
        assert status(c)["groups"] == [GROUP]
        assert [c.get(path).content for path in paths] == originals
        assert [r["player"] for r in calls[0]] == [1, 2]
        for row in calls[0]:
            assert set(row) == {
                "id",
                "player",
                "title",
                "severity",
                "evidence",
                "inference",
                "alternative",
                "suggestion",
            }
        audit = c.get("/v1/state").json()["audits"]["pilot"][0]
        assert (audit["kind"], audit["frames"], audit["result"]) == (
            "grouping",
            0,
            "ok",
        )
    with client(tmp_path) as c:
        assert c.post("/v1/reports/one/group").json()["state"] == "ready"
        after.unlink()
        assert status(c)["state"] == "skipped"
        after.touch()
        assert status(c)["groups"] == [GROUP]
        assert len(calls) == 1


def test_new_plan_groups_once_only_after_last_player(tmp_path):
    db = prepare(tmp_path)
    calls = []

    class Model:
        async def analyze(self, t, plan, images):
            return report(t["player"]["avatar"])

        async def group_findings(self, rows, project):
            calls.append(rows)
            return {"groups": [GROUP]}

    async def case():
        model = Model()
        grouping = Groupings(db, model)
        worker = Worker(db, model, on_final=grouping.after_task)
        await worker.tick()
        assert not calls and not grouping.jobs
        assert db.find("grouping", "one")["state"] == "pending"
        await worker.tick()
        assert grouping.start("one")["state"] == "running"
        await grouping.jobs["one"]
        grouping.after_task("one")
        grouping.recover()
        assert grouping.start("one")["state"] == "ready"
        assert len(calls) == 1

    asyncio.run(case())
    db.db.close()


def test_last_cancel_and_failure_require_manual_retry(tmp_path, monkeypatch):
    db = prepare(tmp_path, third=True)
    last = db.tasks()[-1]["id"]
    db.db.close()
    calls = []

    async def model(self, rows, project):
        calls.append(rows)
        return (
            {"groups": [GROUP]}
            if len(calls) > 1
            else {"groups": [{"title": "越界", "members": [0, 9]}]}
        )

    monkeypatch.setattr("unknownplayer.gateway.Subscription.group_findings", model)
    with client(tmp_path) as c:
        assert c.post("/v1/reports/one/group").status_code == 409
        assert not calls
        c.post(
            "/v1/tasks/" + last + "/control", json={"verb": "cancel"}
        ).raise_for_status()
        wait_for(c, "failed")
        assert len(calls) == 1
        assert len(c.get("/v1/reports/one").json()["findings"]) == 2
        c.post("/v1/reports/one/group").raise_for_status()
        wait_for(c, "ready")
        assert len(calls) == 2


def test_grouping_respects_current_project_policy(tmp_path):
    db = prepare(tmp_path, history=True)
    db.db.close()
    with client(tmp_path) as c:
        project = c.get("/v1/state").json()["projects"][0]
        c.post("/v1/projects", json={**project, "policy": "private"}).raise_for_status()
        assert c.post("/v1/reports/one/group").json()["state"] == "failed"
        assert not c.get("/v1/state").json()["audits"]["pilot"]


@pytest.mark.parametrize(
    "members", [[0, 0], [0, 2], [0, 3], [0, True], [-1, 1], [], [0, 1, 1]]
)
def test_invalid_references_never_merge(members):
    findings = [
        {"task": "a", "severity": "阻断"},
        {"task": "b", "severity": "轻微不便"},
        {"task": "a", "severity": "明显摩擦"},
        {"task": "b", "severity": "正向反馈"},
    ]
    with pytest.raises(ValueError):
        checked_groups({"groups": [{"title": "合并", "members": members}]}, findings)
