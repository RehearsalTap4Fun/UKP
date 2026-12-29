import asyncio
import http.client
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
from unknownplayer.runner import Link, Membership, Refused, Runner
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
        # Resuming opens a new browser and checks the save, which takes several seconds.
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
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


HERE = {"x-workbench": "local"}


@contextmanager
def opened(root):
    """A workbench whose network port really listens, on loopback for the test."""
    app = create_app(root, run=False, lan_port=0)
    lan = app.state.lan
    lan.host = "127.0.0.1"
    with TestClient(app, "http://127.0.0.1") as here:

        def away(method, path, data=None, cookie="", **headers):
            conn = http.client.HTTPConnection("127.0.0.1", lan.port, timeout=10)
            if cookie:
                headers["Cookie"] = cookie
            headers = {"Host": "192.0.2.10:18738", "X-Workbench": "local", **headers}
            conn.request(method, path, json.dumps(data) if data else None, headers)
            answer = conn.getresponse()
            text = answer.read()
            conn.close()
            return answer.status, text, answer.getheader("set-cookie") or ""

        yield here, away, lan


def test_other_computers_see_nothing_without_the_password(tmp_path):
    with opened(tmp_path) as (here, away, lan):
        assert here.post("/v1/devices/code", headers=HERE).status_code == 409
        assert here.get("/v1/state").json()["lan"]["open"] is False
        assert here.post("/v1/lan", json={"open": True}).status_code == 403
        assert here.post("/v1/lan", json={"open": True}, headers=HERE).json()["open"]
        for path in ("/v1/state", "/v1/health", "/v1/frames/x/live.png", "/v1/export/x"):
            assert away("GET", path)[0] == 401
        # Without a password nobody gets in, not even with an empty one.
        assert away("POST", "/v1/login", {"password": ""})[0] == 409
        change = {"password": "correct horse"}
        assert here.post("/v1/lan", json={"password": "short"}, headers=HERE).is_error
        assert here.post("/v1/lan", json=change, headers=HERE).json()["password"]
        assert "correct" not in json.dumps(lan.access.row())
        status, text, cookie = away("POST", "/v1/login", change)
        assert status == 200 and "HttpOnly" in cookie and "SameSite=strict" in cookie
        cookie = cookie.split(";")[0]
        status, text, _ = away("GET", "/v1/state", cookie=cookie)
        state = json.loads(text)
        assert status == 200 and state["local"] is False
        assert here.get("/v1/state").json()["local"] is True
        assert not {"salt", "secret"} & set(state["lan"]) and state["lan"]["password"] is True
        # Reaching this computer is decided on this computer.
        for path in ("/v1/lan", "/v1/launcher/restart"):
            assert away("POST", path, {"open": False}, cookie)[0] == 403
        forged = {"Sec-Fetch-Site": "cross-site"}
        assert away("GET", "/v1/state", cookie=cookie, **forged)[0] == 403
        assert away("GET", "/v1/state", cookie=cookie[:-1] + "x")[0] == 401
        assert away("GET", "/v1/state", cookie="up_access=9999999999.")[0] == 401
        # A new password ends sessions opened with the old one.
        change = {"password": "battery staple"}
        here.post("/v1/lan", json=change, headers=HERE)
        assert away("GET", "/v1/state", cookie=cookie)[0] == 401
        here.post("/v1/lan", json={"open": False}, headers=HERE)
        with pytest.raises(OSError):
            away("GET", "/v1/state")


def test_password_guesses_are_limited(tmp_path):
    with opened(tmp_path) as (here, away, lan):
        change = {"open": True, "password": "correct horse"}
        here.post("/v1/lan", json=change, headers=HERE)
        guesses = [away("POST", "/v1/login", {"password": "guess"})[0] for _ in "12345"]
        assert guesses == [401] * 5
        assert away("POST", "/v1/login", {"password": "correct horse"})[0] == 409
        lan.access.failures.clear()
        assert away("POST", "/v1/login", {"password": "correct horse"})[0] == 200


def test_devices_pair_through_the_open_port_and_the_switch_is_remembered(tmp_path):
    with opened(tmp_path) as (here, away, lan):
        here.post("/v1/lan", json={"open": True}, headers=HERE)
        code = here.post("/v1/devices/code", headers=HERE).json()["code"]
        item = dict(
            protocol=PROTOCOL, code=code[:4] + "-" + code[4:].lower(), name="PC"
        )
        status, text, _ = away("POST", "/v1/device/pair", item)
        key = json.loads(text)["id"]
        assert status == 200
        rows = here.get("/v1/state").json()["devices"]
        assert [(d["id"], d["name"], d["online"]) for d in rows] == [(key, "PC", False)]
        here.post(f"/v1/devices/{key}/remove", headers=HERE)
        assert here.get("/v1/state").json()["devices"] == []
        assert lan.access.row()["open"]
    app = create_app(tmp_path, lan_port=0)
    app.state.lan.host = "127.0.0.1"
    with TestClient(app, "http://127.0.0.1") as here:
        assert here.get("/v1/state").json()["lan"]["open"]


def test_busy_network_port_leaves_the_workbench_running(tmp_path):
    with socket.create_server(("127.0.0.1", 0)) as taken:
        app = create_app(tmp_path, run=False, lan_port=taken.getsockname()[1])
        app.state.lan.host = "127.0.0.1"
        with TestClient(app, "http://127.0.0.1") as here:
            answer = here.post("/v1/lan", json={"open": True}, headers=HERE)
            assert answer.status_code == 409 and "占用" in answer.json()["detail"]
            assert here.get("/v1/state").json()["lan"]["open"] is False


def test_joining_from_the_page_connects_and_leaving_undoes_it(tmp_path):
    async def until(check):
        for _ in range(200):
            if check():
                return
            await asyncio.sleep(0.05)
        raise AssertionError("timed out")

    def make(db, link, games):
        run = Runner(db, link, games, Worker(db, Fake()))
        # Never ask the real CLI whether this computer is signed in.
        run.model.check = signed_in(run.model)
        return run

    def signed_in(model):
        async def check(provider=None):
            model.statuses["claude"] = "订阅已连接"

        return check

    async def case(url, db, hub, publish):
        settings = ExecutionSettings(provider="claude", max_parallel=1)
        seat = Membership(tmp_path / "own", make)
        assert seat.status() == {"joined": False, "error": ""}
        with pytest.raises(Conflict):
            await seat.join(url, "WRONG", "PC", settings)
        with pytest.raises(Conflict):
            await seat.join("nonsense", "WRONG", "PC", settings)
        await seat.join(url, hub.new_code()["code"], "PC", settings)
        await until(lambda: seat.status().get("connected"))
        assert hub.devices()[0]["name"] == "PC" and hub.devices()[0]["online"]
        assert "token" not in json.dumps(seat.status())
        with pytest.raises(Conflict):
            await seat.join(url, hub.new_code()["code"], "PC", settings)
        # Restarting the workbench reconnects without asking again.
        await seat.stop()
        saved = seat.root / "runner.json"
        games = {"pilot": {"url": "http://127.0.0.1:9/", "version": "1"}}
        saved.write_text(json.dumps({**json.loads(saved.read_text()), "games": games}))
        seat = Membership(tmp_path / "own", make)
        seat.start()
        await until(lambda: seat.status().get("connected"))
        key = hub.devices()[0]["id"]
        t = publish(key)[0]["id"]
        await until(lambda: db.get(t).get("runner") == key)
        await seat.leave()
        assert not seat.status()["joined"] and hub.devices() == []
        assert db.get(t)["state"] == "cancelled"
        # Removed over there: this side says so instead of retrying forever.
        await seat.join(url, hub.new_code()["code"], "PC", settings)
        await until(lambda: seat.status().get("connected"))
        hub.remove(hub.devices()[0]["id"])
        await until(lambda: seat.error)
        assert not seat.status()["connected"]
        await seat.leave()
        assert not seat.status()["joined"]

    db, hub, publish = published(tmp_path)
    with served(hub) as url:
        asyncio.run(case(url, db, hub, publish))


def test_only_this_computer_can_join_or_leave(tmp_path):
    item = dict(center="http://127.0.0.1:9", code="X", provider="claude")
    with opened(tmp_path) as (here, away, lan):
        change = {"open": True, "password": "correct horse"}
        here.post("/v1/lan", json=change, headers=HERE)
        cookie = away("POST", "/v1/login", change)[2].split(";")[0]
        for path in ("join", "leave"):
            assert away("POST", "/v1/membership/" + path, item, cookie)[0] == 403
        state = json.loads(away("GET", "/v1/state", cookie=cookie)[1])
        assert state["membership"] is None
        cross = {"Sec-Fetch-Site": "cross-site"}
        assert here.post("/v1/membership/join", json=item).status_code == 403
        refused = here.post(
            "/v1/membership/join", json=item, headers={**HERE, **cross}
        )
        assert refused.status_code == 403
        # A link may open the page itself, but not read data or be embedded.
        visit = {**cross, "Sec-Fetch-Mode": "navigate"}
        document = {**visit, "Sec-Fetch-Dest": "document"}
        assert here.get("/", headers=document).status_code != 403
        assert here.get("/v1/state", headers=document).status_code == 403
        frame = {**visit, "Sec-Fetch-Dest": "iframe"}
        assert here.get("/", headers=frame).status_code == 403
