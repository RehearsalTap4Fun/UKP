"""Mirrored decision frames must outlive disconnects without crossing task boundaries."""

import asyncio
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from test_devices import device, paired, published, served
from test_runtime import page_server
from test_vision import plan
from test_vision_runtime import Script

from unknownplayer.api import create_app
from unknownplayer.hub import Sync
from unknownplayer.runner import Refused
from unknownplayer.schema import ExecutionSettings


def publish(db, key, target="any"):
    p = db.publish(plan(device=target, vision_policy="limited-v1", steps=2), key)
    return db.tasks(p["id"])[0]


def test_old_device_skipped_on_initial_and_repeated_offer_and_receiver_checks(tmp_path):
    db, hub, _ = published(tmp_path)
    with served(hub) as url:
        key, link = paired(hub, url)
        worker = device(tmp_path, link, "http://127.0.0.1:9/")
        row = db.find("device", key)
        t = publish(db, "p", key)
        request = worker.request()
        legacy = deepcopy(request)
        legacy["status"].pop("capabilities", None)
        assert not hub.sync(row, Sync(**legacy))["tasks"]
        assert "视野" in db.get(t["id"])["message"]
        assert "limited-v1" in request["status"]["capabilities"]
        prior = deepcopy(request)
        prior["status"]["capabilities"] = ["web", "limited-v1"]
        assert not hub.sync(row, Sync(**prior))["tasks"]
        answer = hub.sync(row, Sync(**request))
        assert [a["id"] for a in answer["tasks"]] == [t["id"]]
        assert not hub.sync(row, Sync(**legacy))["tasks"]
        worker.db.set_settings(ExecutionSettings(limited_vision_enabled=False))
        worker.apply(answer)
        assert not worker.db.tasks()
        worker.db.set_settings(ExecutionSettings(limited_vision_enabled=True))
        wrong_plan = deepcopy(answer)
        wrong_plan["tasks"][0].pop("feedback_source", None)
        worker.apply(wrong_plan)
        assert not worker.db.tasks()
        bad = deepcopy(answer)
        bad["tasks"][0]["required"].append("new-unsupported-protocol")
        worker.apply(bad)
        assert not worker.db.tasks()
        worker.apply(answer)
        assert len(worker.db.tasks()) == 1
        other = publish(db, "any")
        assert not hub.sync(row, Sync(**worker.request()))["tasks"]
        db.set_settings(ExecutionSettings(limited_vision_enabled=False))
        ready = {**request, "known": [t["id"]]}
        assert not hub.sync(row, Sync(**ready))["tasks"]
        assert "runner" not in db.get(other["id"])


def test_remote_view_replays_after_disconnect_and_cannot_be_replaced_or_read_by_other_tasks(
    tmp_path,
):
    async def case(game, url):
        key, link = paired(hub, url)
        _, stranger = paired(hub, url, "second")
        t = publish(db, "first", key)
        second = publish(db, "second", "local")
        model = Script(
            [
                dict(kind="drag", label="确认充值", x=0.01, y=0.01),
                dict(kind="look", x=0.7, y=0.8),
            ]
        )
        run = device(tmp_path, link, game, model=model)
        await run.sync()
        assert await run.worker.tick()
        done = run.db.get(t["id"])
        assert done["state"] == "done", done["message"]
        event = done["events"][0]
        name = event["vision"]["file"]
        path = f"tasks/{t['id']}/frames/{name}"
        with pytest.raises(Refused) as denied:
            stranger.call("PUT", path, model.images[1][1])
        assert denied.value.status == 410
        link.down = True
        with pytest.raises(OSError):
            await run.sync()
        assert not db.get(t["id"])["events"]
        link.down = False
        link.lose_reply = True
        with pytest.raises(OSError):
            await run.sync()
        await run.sync()
        saved = db.get(t["id"])
        assert saved["state"] == "done"
        assert saved["events"][0]["vision"] == event["vision"]
        assert saved["rejections"][0]["vision"] == done["rejections"][0]["vision"]
        assert len(model.images) == 2
        folder = db.root / "frames" / t["id"]
        assert (folder / name).read_bytes() == model.images[1][1]
        assert (
            folder / saved["rejections"][0]["vision"]["file"]
        ).read_bytes() == model.images[0][1]
        link.call("PUT", path, b"\x89PNG\r\n\x1a\nwrong")
        assert (folder / name).read_bytes() == model.images[1][1]
        with TestClient(
            create_app(db.root, run=False),
            base_url="http://127.0.0.1",
            headers={"X-Workbench": "local"},
        ) as c:
            addr = f"/v1/frames/{t['id']}/{name}"
            assert c.get(addr).content == model.images[1][1]
            assert (
                c.get(addr, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
            )
            assert c.get(f"/v1/frames/{second['id']}/{name}").status_code == 404
            report = c.get("/v1/reports/" + t["plan"])
            assert "vision_seed" not in report.text
            row = report.json()["tasks"][0]
            assert row["events"][0]["view_status"] == "ready"
            assert row["rejections"][0]["view_status"] == "ready"
            assert row["segment"]["decisions"] == 2

    db, hub, _ = published(tmp_path)
    with page_server() as game, served(hub) as url:
        asyncio.run(case(game, url))


def test_view_manifest_is_bound_to_the_receipt_and_committed_png_is_immutable(tmp_path):
    from test_gaze import card
    from test_vision_runtime import Screen

    from unknownplayer.worker import Worker

    db, hub, _ = published(tmp_path)
    with served(hub) as url:
        key, link = paired(hub, url)
        t = publish(db, "p", key)
        run = device(tmp_path, link, "http://127.0.0.1:9/")
        run.worker = Worker(
            run.db, Script([dict(kind="click"), dict(kind="look")]), adapter=Screen
        )
        asyncio.run(run.sync())
        asyncio.run(run.worker.tick())
        local = run.db.get(t["id"])
        local["state"] = "running"
        endpoint = "tasks/" + t["id"]
        a, b = local["events"]
        first = a["vision"]["file"]
        wrong = deepcopy(local)
        wrong["events"][0]["vision"]["file"] = b["vision"]["file"]
        with pytest.raises(Refused) as err:
            link.call("PUT", endpoint, dict(task=wrong))
        assert err.value.status == 422
        with pytest.raises(Refused) as err:
            link.call("PUT", endpoint, dict(task=local))
        assert err.value.status == 409
        assert db.get(t["id"])["events"] == []
        for file in (run.db.root / "frames" / t["id"]).glob("*.png"):
            link.call("PUT", endpoint + "/frames/" + file.name, file.read_bytes())
        for change in (
            {"outside_clear": not a["outside_clear"]},
            {"vision": {**a["vision"], "regions": [[0, 0, 440, 820]]}},
            {"input_sent": False},
        ):
            wrong = deepcopy(local)
            wrong["events"][0].update(change)
            with pytest.raises(Refused) as err:
                link.call("PUT", endpoint, dict(task=wrong))
            assert err.value.status == 422
            assert db.get(t["id"])["events"] == []
        link.call("PUT", endpoint, dict(task=local))
        data = (run.db.root / "frames" / t["id"] / first).read_bytes()
        link.call("PUT", endpoint + "/frames/" + first, data)
        with pytest.raises(Refused) as err:
            link.call("PUT", endpoint + "/frames/" + first, card(bg="black"))
        assert err.value.status == 409
        assert (db.root / "frames" / t["id"] / first).read_bytes() == data
        later = deepcopy(local)
        later["events"][0]["vision"]["regions"][0][0] += 1
        with pytest.raises(Refused) as err:
            link.call("PUT", endpoint, dict(task=later))
        assert err.value.status == 409
        assert db.get(t["id"])["events"][0] == a
