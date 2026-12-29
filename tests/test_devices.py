import asyncio
import json
import socket
import time
from contextlib import contextmanager
from threading import Thread

import pytest
import uvicorn
from fastapi.testclient import TestClient
from test_runtime import Fake, action, page_server

from unknownplayer.api import create_app
from unknownplayer.hub import CODE_TRIES, PROTOCOL, Hub, create_hub_app
from unknownplayer.runner import Link, Refused, Runner
from unknownplayer.schema import ExecutionSettings, Plan, Project
from unknownplayer.store import Conflict, Store
from unknownplayer.worker import Worker


@contextmanager
def served(hub):
    server = uvicorn.Server(
        uvicorn.Config(create_hub_app(hub), port=0, log_level="error", lifespan="off")
    )
    sock = socket.create_server(("127.0.0.1", 0))
    thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join()


class Flaky(Link):
    """A connection the test can cut. It can also lose a reply already acted on."""

    down = False
    lose_reply = False

    def call(self, *args):
        if self.down:
            raise OSError("offline")
        answer = super().call(*args)
        if self.lose_reply:
            self.lose_reply = False
            raise OSError("reply lost")
        return answer


def paired(hub, url, name="Windows"):
    answer = Link(url).call(
        "POST",
        "pair",
        dict(protocol=PROTOCOL, code=hub.new_code()["code"], name=name),
    )
    return answer["id"], Flaky(url, answer["token"])


def device(tmp_path, link, game, *, version="1", model=None):
    db = Store(tmp_path / "device")
    db.set_settings(ExecutionSettings(max_parallel=1, provider="claude"))
    worker = Worker(db, model or Fake())
    games = {"pilot": {"url": game, "version": version}}
    return Runner(db, link, games, worker)


def published(tmp_path, *, steps=1):
    db = Store(tmp_path / "center")
    # Only reachable on the workbench's own computer, so the device needs its own.
    data = dict(name="试点", url="http://127.0.0.1:9/", version="1")
    data.update(policy="public", safe=True)
    p = db.set_project(Project(id="pilot", revision=1, **data))
    chosen = [x for x in db.all("player") if x.get("project") == p["id"]][:1]
    hub = Hub(db)

    def publish(target, key="one"):
        plan = Plan(title="验证", project="pilot", players=chosen, steps=steps)
        db.publish(plan.model_copy(update={"device": target}), key)
        return db.tasks(plan.id)

    return db, hub, publish


def test_task_runs_on_the_device_and_the_workbench_holds_the_whole_record(tmp_path):
    async def case(game, url, db, hub, publish):
        key, link = paired(hub, url)
        t = publish(key)[0]
        assert db.claim("pc:local") is None
        run = device(tmp_path, link, game)
        await run.sync()
        assert db.get(t["id"])["runner"] == key
        local = run.db.get(t["id"])
        assert local["build"]["url"] == game and local["provider"] == "claude"
        assert await run.worker.tick()
        await run.sync()
        done = db.get(t["id"])
        assert done["state"] == "done" and done["report"]["scores"]
        assert done["provider"] == "claude" and len(done["events"]) == 1
        # The plan stays as published. Only the device used its own address.
        assert done["build"]["url"] == "http://127.0.0.1:9/"
        for side in ("before", "after"):
            name = done["events"][0][side]
            sent = run.db.root / "frames" / t["id"] / name
            assert (
                db.root / "frames" / t["id"] / name
            ).read_bytes() == sent.read_bytes()
        assert not (db.root / "sessions" / (t["id"] + ".json")).exists()
        # Nothing is left to say, and nothing is offered again.
        assert run.request()["known"] == []
        await run.sync()
        assert db.get(t["id"]) == done and len(run.db.tasks()) == 1

    db, hub, publish = published(tmp_path)
    with page_server() as game, served(hub) as url:
        asyncio.run(case(game, url, db, hub, publish))


def test_run_continues_offline_and_catches_up(tmp_path):
    async def case(game, url, db, hub, publish):
        key, link = paired(hub, url)
        t = publish(key)[0]
        run = device(tmp_path, link, game)
        link.lose_reply = True
        with pytest.raises(OSError):
            await run.sync()
        # Assigned here, unheard there. The next call offers it again.
        assert db.get(t["id"])["runner"] == key and not run.db.tasks()
        await run.sync()
        assert len(run.db.tasks()) == 1
        link.down = True
        await run.worker.tick()
        with pytest.raises(OSError):
            await run.sync()
        assert run.db.get(t["id"])["state"] == "done"
        # Restarting the workbench doesn't disturb a run it can't see.
        db.recover()
        assert db.get(t["id"])["state"] == "queued" and db.claim("pc:local") is None
        link.down = False
        # The final report may arrive while its reply is lost.
        real, calls = link.call, []

        def drop_after_report(method, path, data):
            answer = real(method, path, data)
            if path == "tasks/" + t["id"] and not calls:
                calls.append(path)
                raise OSError("reply lost")
            return answer

        link.call = drop_after_report
        with pytest.raises(OSError):
            await run.sync()
        done = db.get(t["id"])
        assert done["state"] == "done"
        await run.sync()
        assert db.get(t["id"]) == done and run.request()["known"] == []

    db, hub, publish = published(tmp_path)
    with page_server() as game, served(hub) as url:
        asyncio.run(case(game, url, db, hub, publish))


def test_pause_resume_and_cancel_reach_a_running_device(tmp_path):
    class Slow(Fake):
        async def decide(self, task, image):
            await asyncio.sleep(0.4)
            return action(x=0.2 + 0.1 * len(task["events"]))

    async def until(run, check):
        for _ in range(80):
            await run.sync()
            if check():
                return
            await asyncio.sleep(0.1)
        raise AssertionError("timed out")

    async def case(game, url, db, hub, publish):
        key, link = paired(hub, url)
        t = publish(key)[0]["id"]
        run = device(tmp_path, link, game, model=Slow())
        await run.sync()
        job = asyncio.create_task(run.worker.run())
        await until(run, lambda: len(db.get(t)["events"]) >= 1)
        assert db.control(t, "pause")["state"] == "pausing"
        # An older report must not hide that a pause was asked for.
        await run.push(run.db.get(t))
        assert db.get(t)["state"] == "pausing"
        await until(run, lambda: db.get(t)["state"] == "paused")
        steps = len(db.get(t)["events"])
        await asyncio.sleep(1.5)
        assert len(run.db.get(t)["events"]) == steps
        db.control(t, "resume")
        await until(run, lambda: len(db.get(t)["events"]) > steps)
        db.control(t, "cancel")
        assert db.get(t)["state"] == "cancelling"
        await until(run, lambda: db.get(t)["state"] == "cancelled")
        assert run.db.get(t)["state"] == "cancelled"
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)

    db, hub, publish = published(tmp_path, steps=30)
    with page_server() as game, served(hub) as url:
        asyncio.run(case(game, url, db, hub, publish))


def test_lost_device_can_be_cancelled_and_hears_of_it_later(tmp_path):
    async def case(url, db, hub, publish):
        key, link = paired(hub, url)
        t = publish(key)[0]["id"]
        run = device(tmp_path, link, "http://127.0.0.1:9/")
        await run.sync()
        assert db.control(t, "cancel")["state"] == "cancelling"
        assert db.control(t, "cancel")["state"] == "cancelled"
        with pytest.raises(Conflict):
            db.control(t, "resume")
        await run.sync()
        assert run.db.get(t)["state"] == "cancelled"
        assert run.request()["known"] == []

    db, hub, publish = published(tmp_path)
    with served(hub) as url:
        asyncio.run(case(url, db, hub, publish))


def test_assignment_respects_target_capacity_and_game_version(tmp_path):
    async def case(url, db, hub, publish):
        key, link = paired(hub, url)
        other, _ = paired(hub, url, "其他")
        run = device(tmp_path, link, "http://127.0.0.1:9/", version="2")
        t = publish(key)[0]["id"]
        await run.sync()
        assert not run.db.tasks() and "版本是 2" in db.get(t)["message"]
        run.games = {}
        await run.sync()
        assert not run.db.tasks() and "设置地址" in db.get(t)["message"]
        run.games = {"pilot": {"url": "http://127.0.0.1:9/", "version": "1"}}
        db.control(t, "cancel")
        assert db.get(t)["state"] == "cancelled"
        reserved = publish(other, "two")[0]["id"]
        local = publish(None, "three")[0]["id"]
        first, second = (publish("any", k)[0]["id"] for k in ("four", "five"))
        await run.sync()
        await run.sync()
        # One at a time, never what was meant for another computer.
        assert [x["id"] for x in run.db.tasks()] == [first]
        assert db.claim("pc:local")["id"] == local
        db.set_settings(ExecutionSettings(max_parallel=5))
        assert db.claim("pc:local", slot="b")["id"] == second
        assert db.claim("pc:local", slot="c") is None
        assert "runner" not in db.get(reserved)
        with pytest.raises(Conflict):
            publish("nobody", "six")

    db, hub, publish = published(tmp_path)
    with served(hub) as url:
        asyncio.run(case(url, db, hub, publish))


def test_project_change_stops_the_run_on_the_device(tmp_path):
    async def case(url, db, hub, publish):
        key, link = paired(hub, url)
        t = publish(key)[0]["id"]
        run = device(tmp_path, link, "http://127.0.0.1:9/")
        await run.sync()
        p = db.find("project", "pilot")
        db.set_project(Project(**{**p, "policy": "private"}))
        await run.sync()
        assert run.db.find("project", "pilot")["policy"] == "private"
        assert run.db.get(t)["state"] == "blocked"
        await run.sync()
        assert db.get(t)["state"] == "blocked"

    db, hub, publish = published(tmp_path)
    with served(hub) as url:
        asyncio.run(case(url, db, hub, publish))


def test_only_paired_devices_reach_their_own_tasks(tmp_path):
    db, hub, publish = published(tmp_path)
    with served(hub) as url:
        code = hub.new_code()["code"]
        wrong = dict(protocol=PROTOCOL, code="WRONG", name="x")
        for _ in range(CODE_TRIES):
            with pytest.raises(Refused):
                Link(url).call("POST", "pair", wrong)
        with pytest.raises(Refused):
            Link(url).call("POST", "pair", {**wrong, "code": code})
        code = hub.new_code()["code"]
        with pytest.raises(Refused) as old:
            Link(url).call("POST", "pair", {**wrong, "code": code, "protocol": 0})
        assert old.value.status == 426
        a, link = paired(hub, url)
        _, stranger = paired(hub, url, "其他")
        token = link.token
        assert token not in json.dumps(db.all("device")) + json.dumps(hub.devices())
        run = device(tmp_path, link, "http://127.0.0.1:9/")
        t = publish(a)[0]["id"]
        asyncio.run(run.sync())
        body = dict(task=run.db.get(t), ack="")
        png = b"\x89PNG\r\n\x1a\n"

        def status(link, method, path, data):
            with pytest.raises(Refused) as exc:
                link.call(method, path, data)
            return exc.value.status

        assert status(stranger, "PUT", "tasks/" + t, body) == 410
        assert status(stranger, "PUT", f"tasks/{t}/frames/0001-after.png", png) == 410
        assert status(Link(url), "PUT", "tasks/" + t, body) == 401
        assert status(Link(url, "guess"), "POST", "sync", {}) == 401
        assert status(link, "PUT", f"tasks/{t}/frames/..%5Cx.png", png) == 422
        assert status(link, "PUT", f"tasks/{t}/frames/0001-after.png", b"no") == 422
        bad = dict(seq=1, before="../../x", after="0001-after.png")
        bad = {**body, "task": {**body["task"], "events": [bad]}}
        assert status(link, "PUT", "tasks/" + t, bad) == 422
        # Nothing the device sends can change the plan, the player or the game.
        forged = {**body["task"], "plan": "x", "player": {}, "build": {}, "runner": "x"}
        before = db.get(t)
        link.call("PUT", "tasks/" + t, {"task": forged, "ack": ""})
        after = db.get(t)
        assert all(after[k] == before[k] for k in ("plan", "player", "build", "runner"))
        # This port has no other routes.
        assert status(link, "GET", "../state", b"") == 404
        hub.remove(a)
        assert status(link, "POST", "sync", {}) == 401
        assert db.get(t)["state"] == "cancelled"


def test_workbench_lists_devices_and_needs_the_switch(tmp_path):
    headers = {"x-workbench": "local"}
    with TestClient(create_app(tmp_path / "a", run=False), "http://127.0.0.1") as c:
        assert c.post("/v1/devices/code", headers=headers).status_code == 409
        assert c.get("/v1/state").json()["devices"] == []
    app = create_app(tmp_path / "b", run=False, lan=True)
    with TestClient(app, "http://127.0.0.1") as c:
        assert c.post("/v1/devices/code").status_code == 403
        code = c.post("/v1/devices/code", headers=headers).json()["code"]
        with TestClient(create_hub_app(app.state.hub)) as lan:
            item = dict(protocol=PROTOCOL, code=code[:4] + "-" + code[4:].lower())
            key = lan.post("/v1/device/pair", json={**item, "name": "PC"}).json()["id"]
            assert lan.get("/v1/state").status_code == 404
        rows = c.get("/v1/state").json()["devices"]
        assert [(d["id"], d["name"], d["online"]) for d in rows] == [(key, "PC", False)]
        c.post(f"/v1/devices/{key}/remove", headers=headers)
        assert c.get("/v1/state").json()["devices"] == []
