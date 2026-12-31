"""A person's session, played here by a script in a local page. No model, no online game."""

import asyncio
import json
from contextlib import suppress

import pytest
from fastapi.testclient import TestClient
from playwright.async_api import Error
from test_runtime import action, page_server
from test_vision_runtime import run

from unknownplayer.api import create_app
from unknownplayer.human import Humans, Invitation, Remark
from unknownplayer.schema import Project
from unknownplayer.store import Conflict, Store
from unknownplayer.web import Browser

PAGE = """<style>button{display:block;width:200px;height:60px}</style>
<input id=n style="display:block;width:200px;height:30px;position:fixed;top:0;left:0">
<div style="position:fixed;top:40px;left:0;background:#fff">
<button id=go onclick="this.innerText='欢迎 '+n.value;this.style.background='red'">开始</button>
<button id=off disabled>挖开 600</button><p id=p>说明文字</p></div>"""


def database(folder, url):
    db = Store(folder)
    project = db.set_project(
        Project(id="g", name="g", url=url, version="v1", policy="public", safe=True)
    )
    assert project["revision"]
    return db


def session(folder, script, extra=PAGE, **options):
    async def scenario(url):
        db = database(folder, url)
        humans = Humans(db)
        row = humans.start(
            Invitation(project="g", person="甲", **options), headless=True
        )
        await asyncio.wait_for(humans.session.ready.wait(), 30)
        await script(humans, humans.session.page)
        await asyncio.wait_for(humans.job, 30)
        found = db.find("human", row["id"])
        db.db.close()
        return found

    with page_server(extra) as url:
        return asyncio.run(scenario(url))


def test_taps_are_recorded_without_pictures_or_what_was_typed(tmp_path):
    async def script(humans, page):
        await page.mouse.click(50, 15)
        await page.keyboard.type("SecretName")
        await page.mouse.click(60, 60)
        await page.wait_for_timeout(1200)
        await page.mouse.click(60, 60)
        await page.mouse.click(60, 130)
        await page.wait_for_timeout(1200)
        await page.mouse.move(100, 60)
        await page.mouse.down()
        await page.mouse.move(180, 70, steps=4)
        await page.mouse.up()
        await page.mouse.wheel(0, 100)
        await page.wait_for_timeout(300)
        await page.close()

    row = session(tmp_path, script)
    assert row["state"] == "done" and row["end"] == "left"
    events = row["events"]
    assert [e["kind"] for e in events] == [
        "nickname",
        "click",
        "click",
        "click",
        "drag",
        "scroll",
    ]
    assert [e["seq"] for e in events] == list(range(1, 7))
    first, second = events[1], events[2]
    assert first["target"] == {"text": "开始", "role": "button", "clickable": True}
    assert first["changed"] is True
    # Their name comes back on the page, but not into the record.
    assert second["target"]["text"].strip() == "欢迎"
    assert events[3]["target"]["clickable"] is False and events[3]["changed"] is False
    times = [e["at"] for e in events]
    assert times == sorted(times) and row["seconds"] >= times[-1]
    assert "SecretName" not in json.dumps(row, ensure_ascii=False)
    # Neither the store nor its folder keeps anything else about them.
    assert b"SecretName" not in b"".join(
        p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()
    )
    assert not list(tmp_path.rglob("*.png")) + list(tmp_path.rglob("*.jp*g"))


def test_taps_beside_a_shrunk_game_are_not_taps_in_it(tmp_path):
    async def script(humans, page):
        w, h = await page.evaluate("[innerWidth, innerHeight]")
        # Raw input is given in screen pixels; the page divides them by the scale.
        scale = humans.session.row["scale"]
        cdp = await page.context.new_cdp_session(page)

        async def tap(x, y, to=None):
            for kind, (a, b) in (("mousePressed", (x, y)), ("mouseReleased", to or (x, y))):
                await cdp.send(
                    "Input.dispatchMouseEvent",
                    dict(
                        type=kind,
                        x=a * scale,
                        y=b * scale,
                        button="left",
                        clickCount=1,
                    ),
                )

        await page.evaluate(
            """() => {
                window.outside = 0;
                addEventListener('pointerdown', e => {
                    if (e.clientX >= innerWidth || e.clientY >= innerHeight) outside++;
                }, true);
            }"""
        )
        await tap(w + 90, 60)
        await tap(w + 90, 60, (60, 60))
        await tap(60, h + 40)
        await cdp.send(
            "Input.dispatchMouseEvent",
            dict(
                type="mouseWheel",
                x=(w + 90) * scale,
                y=60 * scale,
                deltaX=0,
                deltaY=80,
            ),
        )
        await page.wait_for_timeout(200)
        seen.append(await page.evaluate("outside"))
        await tap(w - 2, 60)
        await page.wait_for_timeout(200)
        await page.close()

    seen = []
    events = session(tmp_path, script)["events"]
    assert seen[0] == 3, "the page never saw the outside taps, so this proves nothing"
    assert len(events) == 1 and 0.99 < events[0]["x"] < 1


def test_time_limit_ends_normally(tmp_path, monkeypatch):
    monkeypatch.setattr("unknownplayer.human.MINUTE", 1)

    async def script(humans, page):
        pass

    row = session(tmp_path, script, minutes=1)
    assert (row["state"], row["end"]) == ("done", "limit")
    assert row["seconds"] >= 0.5


@pytest.mark.parametrize("how", ["crash", "browser"])
def test_losing_the_browser_is_not_leaving(tmp_path, how):
    async def script(humans, page):
        await page.mouse.click(60, 60)
        await page.wait_for_timeout(100)
        if how == "crash":
            with suppress(Error):
                await page.goto("chrome://crash")
        else:
            cdp = await page.context.browser.new_browser_cdp_session()
            with suppress(Error):
                await cdp.send("Browser.crash")

    row = session(tmp_path, script)
    assert (row["state"], row["end"]) == ("error", "error")
    assert row["detail"] and len(row["events"]) == 1


def test_time_in_another_window_is_not_play(tmp_path):
    async def script(humans, page):
        tell = humans.session.record
        source = {"frame": page.main_frame}
        now = await page.evaluate("Date.now()")
        await tell(source, {"kind": "away", "time": now - 900})
        await tell(source, {"kind": "back", "time": now - 100})
        assert humans.session.away == pytest.approx(0.8, abs=0.01)
        humans.session.row["minutes"] = 0
        await page.close()

    assert session(tmp_path, script)["seconds"] < 30


def test_one_person_at_a_time_and_consent_can_be_withdrawn_during_play(tmp_path):
    async def scenario(url):
        db = database(tmp_path, url)
        humans = Humans(db)
        row = humans.start(Invitation(project="g", person="甲"), headless=True)
        with pytest.raises(Conflict):
            humans.start(Invitation(project="g", person="乙"), headless=True)
        await asyncio.wait_for(humans.session.ready.wait(), 30)
        await humans.session.page.mouse.click(60, 60)
        humans.remark(row["id"], Remark(why="没意思"))
        humans.job, playing = None, humans.job
        with pytest.raises(Conflict, match="两边"):
            humans.start(Invitation(project="g", person="甲", group="check"))
        humans.job = playing
        await humans.delete(row["id"])
        assert not humans.busy and db.all("human") == []
        with pytest.raises(Conflict):
            humans.remark(row["id"], Remark(why="x"))
        db.db.close()

    with page_server(PAGE) as url:
        asyncio.run(scenario(url))


def test_a_simulated_player_describes_the_control_the_same_way(tmp_path):
    from types import SimpleNamespace

    async def look(url):
        task = dict(
            id="t", alias="UPx", build=dict(url=url, width=440, height=820, masks=[])
        )
        async with Browser(SimpleNamespace(root=tmp_path), task) as tab:
            await tab.check(action(x=60 / 440, y=60 / 820))
            enabled = tab.target
            await tab.check(action(x=60 / 440, y=130 / 820))
            disabled = tab.target
            await tab.check(action(kind="wait"))
            return enabled, disabled, tab.target

    with page_server(PAGE) as url:
        enabled, disabled, nothing = asyncio.run(look(url))
    assert enabled == {"text": "开始", "role": "button", "clickable": True}
    assert disabled == {"text": "挖开 600", "role": "button", "clickable": False}
    assert nothing is None


def test_a_target_is_stored_but_never_sent_to_the_model(tmp_path):
    from unknownplayer.gateway import player_context

    task, _, model = run(tmp_path, [dict(kind="click"), dict(kind="stop")])
    task["events"][0]["target"] = {"text": "PRIVATE", "role": "a", "clickable": True}
    assert "PRIVATE" not in json.dumps(player_context(task), ensure_ascii=False)
    assert all("target" not in json.dumps(c) for c in model.contexts)


def test_pages_list_records_without_events_and_close_interrupted_ones(tmp_path):
    db = Store(tmp_path)
    row = dict(
        id="h1",
        project="g",
        state="playing",
        events=[dict(seq=1, at=4.5)],
        seconds=0,
    )
    with db.tx():
        db.put("human", row)
    Humans(db).recover()
    assert db.find("human", "h1")["state"] == "error"
    assert db.find("human", "h1")["seconds"] == 4.5
    db.db.close()
    with TestClient(
        create_app(tmp_path, run=False),
        base_url="http://127.0.0.1",
        headers={"x-workbench": "local"},
    ) as c:
        listed = c.get("/v1/human").json()
        assert listed[0]["count"] == 1 and "events" not in listed[0]
        assert c.get("/v1/human/h1").json()["events"]
        assert "h1" not in c.get("/v1/state").text
        bad = dict(project="nope", person="甲")
        assert c.post("/v1/human", json=bad).status_code == 409
        assert c.post("/v1/human/h1/delete", json={}).status_code == 200
        assert c.get("/v1/human").json() == []


def test_comparison_takes_only_people_new_to_this_build(tmp_path):
    db = Store(tmp_path)
    build = dict(id="g", version="v2", revision=2, width=440, height=820)

    def played(person, started, version="v2", revision=2, **other):
        return dict(
            id=f"{person}{started}",
            source="human",
            project="g",
            person=person,
            group="tune",
            insider=False,
            minutes=15,
            version=version,
            revision=revision,
            state="done",
            end="limit",
            started=started,
            seconds=900,
            events=[],
            **{"why": "PRIVATE", **other},
        )

    knows = {**played("了解", 5), "insider": True}
    rows = [
        played("新人", 1),
        played("老手", 1, "v1", 1),
        played("老手", 2),
        played("了解", 4),
        knows,
        {**played("正在", 6), "state": "playing"},
    ]
    task = dict(
        id="t",
        plan="p",
        project="g",
        created=1,
        mode="natural",
        build=build,
        player=dict(id="a"),
        state="done",
        finish="达到计划时长",
        minutes=4,
        seconds=240,
        events=[],
    )
    with db.tx():
        for row in rows:
            db.put("human", row)
        moved = {**build, "revision": 3}
        batches = dict(
            p=[{}],
            q=[{}, {"state": "paused"}],
            r=[{"parent": "t"}],
            s=[{"build": moved}],
            t=[{"events": [dict(kind="click", revision=1)]}],
        )
        for plan, changes in batches.items():
            db.put("plan", dict(id=plan, project="g", build=build))
            for i, change in enumerate(changes):
                db.put("task", {**task, "id": f"{plan}{i}", "plan": plan, **change})
    result = Humans(db).against("p", "tune")
    assert result["blocked"] == [] and result["horizon"] == 240
    assert result["human"]["people"] == 1
    assert result["human"]["excluded"] == {"insider": 2, "earlier": 1}
    for plan, why in (
        ("q", "全部玩完"),
        ("r", "从头"),
        ("s", "换过"),
        ("t", "换过"),
        ("none", "没有"),
    ):
        with pytest.raises(Conflict, match=why):
            Humans(db).against(plan, "tune")
    db.db.close()
    with TestClient(
        create_app(tmp_path, run=False),
        base_url="http://127.0.0.1",
        headers={"x-workbench": "local"},
    ) as c:
        answer = c.get("/v1/human/compare/p")
        assert answer.status_code == 200 and "PRIVATE" not in answer.text
        assert "新人" not in answer.text
        empty = c.get("/v1/human/compare/p?group=check").json()
        assert empty["blocked"] == ["empty_group"]
        assert c.get("/v1/human/compare/q").status_code == 409


def test_reuse_across_groups_is_caught_even_on_an_older_build(tmp_path):
    db = Store(tmp_path)
    row = dict(person="甲", project="g", insider=False, state="done")
    with db.tx():
        for i, group in ((1, "tune"), (2, "check")):
            db.put(
                "human",
                {**row, "id": str(i), "group": group, "started": i}
                | {"version": "v", "revision": i},
            )
    with pytest.raises(Conflict, match="两种用途"):
        Humans(db).newcomers("g", "v", 2)
    db.db.close()
