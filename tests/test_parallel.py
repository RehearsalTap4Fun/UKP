import asyncio
import json
from contextlib import suppress
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from unknownplayer.api import create_app
from unknownplayer.gateway import Subscription, Unavailable
from unknownplayer.schema import TEMPLATES, Plan
from unknownplayer.store import Store
from unknownplayer.worker import Worker


def test_parallel_setting_is_local_and_persists_without_updating_projects(tmp_path):
    def client():
        return TestClient(
            create_app(tmp_path, run=False),
            base_url="http://127.0.0.1",
            headers={"X-Workbench": "local"},
        )

    with client() as c:
        state = c.get("/v1/state").json()
        assert state.get("max_parallel") == 5
        plan = {"title": "已有计划", "project": "pilot", "players": TEMPLATES[:2]}
        c.post("/v1/plans/before/publish", json=plan).raise_for_status()
        tasks = c.get("/v1/state").json()["tasks"]
        for invalid in (0, 25, 1.5, True, "2", None):
            assert (
                c.post("/v1/settings", json={"max_parallel": invalid}).status_code
                == 422
            )
        assert c.post("/v1/settings", json={}).status_code == 422
        c.post("/v1/settings", json={"max_parallel": 2}).raise_for_status()
    with client() as c:
        updated = c.get("/v1/state").json()
        assert updated["max_parallel"] == 2
        assert updated["projects"] == state["projects"]
        assert updated["tasks"] == tasks


async def until(condition, timeout=4):
    async def poll():
        while not condition():
            await asyncio.sleep(0.03)

    await asyncio.wait_for(poll(), timeout)


def test_five_slots_across_plans_resize_and_release_independently(tmp_path):
    db = Store(tmp_path)
    for key, limits in (("first", {"unlimited_time": True}), ("next", {"steps": 1})):
        db.publish(
            Plan(project="pilot", players=TEMPLATES[:4], title=key, **limits), key
        )
    ids = [t["id"] for t in db.tasks()]

    class Hold(Worker):
        async def execute(self, task):
            await asyncio.Event().wait()

    def running():
        return [t["id"] for t in db.tasks() if t["state"] == "running"]

    async def case():
        worker = Hold(db, None)
        loop = asyncio.create_task(worker.run())
        try:
            await until(lambda: len(running()) >= 1)
            await asyncio.sleep(0.1)
            assert running() == ids[:5]
            assert len({t["slot"] for t in db.tasks() if t["lease"]}) == 5
            assert db.claim("other") is None
            db.control(ids[1], "pause")
            await until(lambda: db.get(ids[5])["state"] == "running")
            assert db.get(ids[1])["state"] == "paused"
            assert running() == [ids[0], *ids[2:6]]
            db.set_parallel_limit(3)
            db.control(ids[0], "cancel")
            await until(lambda: db.get(ids[0])["state"] == "cancelled")
            assert running() == ids[2:6]
            assert db.claim("other") is None
            db.set_parallel_limit(6)
            await until(lambda: running() == ids[2:])
            assert all(t["attempt"] == 1 for t in db.tasks())
        finally:
            loop.cancel()
            with suppress(asyncio.CancelledError):
                await loop
        assert not any(t["lease"] for t in db.tasks())

    asyncio.run(case())


def test_model_calls_overlap_with_separate_outputs_and_shared_quota(
    tmp_path, monkeypatch
):
    db = Store(tmp_path)
    db.publish(Plan(project="pilot", players=TEMPLATES[:2], title="测试"), "test")
    tasks = [db.claim("one"), db.claim("two")]
    model = Subscription(db)
    folders = set()

    async def cli(cmd, folder, input_data=b"", **kwargs):
        if "status" in cmd:
            return 0, "Logged in using ChatGPT"
        if input_data.endswith(b"limit"):
            return 1, "usage_limit_reached"
        folders.add(folder)
        data = input_data.decode().splitlines()[-1]
        (Path(folder) / "answer.json").write_text(json.dumps({"owner": data}))
        await until(lambda: len(folders) == 2, timeout=1)
        return 0, "model: " + data

    monkeypatch.setattr("unknownplayer.gateway.execute", cli)
    monkeypatch.setattr("unknownplayer.gateway.executable", lambda: "codex")

    def send(t, prompt):
        return model.infer(prompt, {}, project=t["build"], kind="decision", task=t)

    async def case():
        result = await asyncio.gather(*(send(t, t["id"]) for t in tasks))
        assert result == [{"owner": t["id"]} for t in tasks]
        assert [t["model"] for t in tasks] == [t["id"] for t in tasks]
        audits = {row["task"]: row for row in db.recent_audit("pilot")}
        for t in tasks:
            row = audits[t["id"]]
            assert row["provider"] == "codex"
            assert row["player_policy"] == t["player_policy"]
            assert row["model"] == t["call_model"] == t["id"]
        with pytest.raises(Unavailable) as first:
            await send(tasks[0], "limit")
        assert first.value.cause == "quota"
        with pytest.raises(Unavailable) as second:
            await send(tasks[1], "later")
        assert second.value.cause == "quota" and 0 < second.value.delay <= 300
        assert len(db.recent_audit("pilot")) == 3

    asyncio.run(case())
