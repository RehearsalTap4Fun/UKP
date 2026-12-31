"""No online play: use scripted decisions with an instrumented adapter or a local page."""

import asyncio

import pytest
from test_gaze import card
from test_runtime import Fake, action, page_server, start
from test_vision import plan

from unknownplayer.analysis import segment_stats
from unknownplayer.api import public_events
from unknownplayer.gateway import Unavailable, player_context
from unknownplayer.patience import ledger
from unknownplayer.schema import FeedbackDecision
from unknownplayer.store import Store
from unknownplayer.web import Browser, change
from unknownplayer.worker import Worker


class Screen:
    capabilities = frozenset({"web", "limited-v1", "personal-feedback-v1"})

    def __init__(self, db, task):
        self.sent = []
        self.checkpoints = 0
        self.image = card()
        self.checked = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def frame(self, observe=True):
        return self.image

    async def same_player(self):
        return True

    async def fresh(self, image, a):
        assert image == self.image
        return True

    async def check(self, a):
        self.checked.append(a.kind)
        if a.label == "受保护":
            raise Unavailable("policy", "受保护控件或站外操作")

    async def send(self, a):
        self.sent.append(a.kind)
        return 0

    async def checkpoint(self):
        self.checkpoints += 1


class Script(Fake):
    def __init__(self, rows):
        self.rows = iter(rows)
        self.images, self.contexts = [], []

    async def decide(self, t, image):
        self.images.append((image.name, image.read_bytes()))
        self.contexts.append(player_context(t))
        row = next(self.rows, None)
        if isinstance(row, FeedbackDecision):
            return row
        return action(kind="stop") if row is None else action(**row)


def use_old_feedback(db):
    """Recreate the stored shape of a limited plan published before separation."""
    with db.tx():
        task = db.tasks()[0]
        snapshot = db.find("plan", task["plan"])
        for row in (snapshot, task):
            row.pop("feedback_source", None)
        task["required"] = ["web", "limited-v1"]
        db.put("plan", snapshot)
        db.put("task", task)


def run(tmp_path, rows, *, adapter=Screen, old_feedback=False, **options):
    db = Store(tmp_path)
    db.publish(
        plan(**{"steps": len(rows), "vision_policy": "limited-v1", **options}), "p"
    )
    if old_feedback:
        use_old_feedback(db)
    model = Script(rows)
    screen = adapter(db, db.tasks()[0])

    def factory(*args):
        return screen

    factory.capabilities = screen.capabilities
    asyncio.run(Worker(db, model, adapter=factory).tick())
    return db.tasks()[0], screen, model


def test_look_cost_and_two_look_limit_without_click_or_free_extra_call(tmp_path):
    look = dict(kind="look", x=0.03, y=0.04)
    rows = [
        look,
        look,
        dict(kind="wait"),
        look,
        dict(kind="click", x=0.03, y=0.04),
        look,
    ]
    task, screen, model = run(tmp_path, rows)
    assert task["state"] == "done", task["message"]
    assert len(model.images) == 6 and all(
        image != screen.image for _, image in model.images
    )
    assert [e["kind"] for e in task["events"]] == [
        "look",
        "look",
        "wait",
        "click",
        "look",
    ]
    assert screen.sent == ["wait", "click"] and screen.checkpoints == 5
    assert task["skipped_count"] == 1
    assert task["seconds"] == pytest.approx(9.99, abs=0.12)
    assert [c["can_look"] for c in model.contexts] == [
        True,
        True,
        False,
        False,
        False,
        True,
    ]
    assert not task["events"][0]["input_sent"]
    assert task["events"][0]["played"] == 0.33
    assert task["events"][0]["timing_ms"]["execution"] == 0
    first, second = task["events"][:2]
    assert first["vision"]["file"] != second["vision"]["file"]
    folder = tmp_path / "frames" / task["id"]
    assert (folder / first["vision"]["file"]).read_bytes() == model.images[0][1]
    assert (folder / first["before"]).read_bytes() == screen.image
    assert (folder / second["vision"]["file"]).read_bytes() == model.images[1][1]
    assert second["vision"]["regions"][0][:2] == [13, 33]
    assert len(task["rejections"]) == 1 and task["rejections"][0]["decision"] == 4
    assert all((folder / r["vision"]["file"]).exists() for r in task["rejections"])
    stats = segment_stats(task)
    assert stats["decisions"] == 6 and stats["looks"] == 3 and stats["inputs"] == 1


def test_outside_drag_and_nickname_cost_decisions_but_send_nothing(tmp_path):
    rows = [
        dict(kind="drag", x=0.01, y=0.01, end_x=0.5, end_y=0.5),
        dict(kind="nickname", x=0.01, y=0.01),
        dict(kind="drag", x=0.5, y=0.5, end_x=0.01, end_y=0.01),
    ]
    t, screen, model = run(tmp_path, rows, unlimited_time=True)
    assert t["state"] == "done" and t["finish"] == "达到步数上限"
    assert len(model.images) == 3 and not screen.sent and not t["events"]
    assert [r["kind"] for r in t["rejections"]] == ["drag", "nickname", "drag"]
    assert t["seconds"] == 9 and not t["memory"]
    assert all("label" not in r for r in t["rejections"])
    assert len({r["vision"]["file"] for r in t["rejections"]}) == 3
    assert segment_stats(t)["first_click"] is None


def test_first_click_separates_intent_and_unfocused_input_without_leaking_reason(
    tmp_path,
):
    rows = [
        dict(kind="click", label="受保护", x=0.02, y=0.01),
        dict(kind="click", x=0.03, y=0.04),
        dict(kind="click", x=0.6, y=0.65),
    ]
    t, screen, model = run(tmp_path, rows)
    assert t["state"] == "done"
    assert screen.sent == ["click", "click"]
    assert screen.checked == ["click"] * 3
    assert t["events"][0]["outside_clear"] is True
    assert "受保护控件" not in str(model.contexts[1])
    assert "changed" not in model.contexts[2]["recent"][0]
    stats = segment_stats(t)
    assert stats["first_click"]["outside_clear"] is True
    assert (
        stats["first_click"]["x"] == 0.03 and stats["first_intent_point"]["x"] == 0.02
    )
    assert t["rejections"][0]["x"] == 0.02


@pytest.mark.parametrize("policy", ["full", "limited-v1"])
def test_no_look_in_disabled_groups(tmp_path, policy):
    t, screen, _ = run(
        tmp_path, [dict(kind="look")], vision_policy=policy, allow_look=False
    )
    assert t["state"] == "done" and not screen.sent and not t["events"]
    assert t["skipped_count"] == 1


def test_render_failure_pauses_without_any_decision_or_full_fallback(
    tmp_path, monkeypatch
):
    def broken(*args, **kw):
        raise ValueError("no view")

    monkeypatch.setattr("unknownplayer.vision.Gaze.observe", broken)
    t, screen, model = run(tmp_path, [dict(kind="click")])
    assert t["state"] == "blocked" and t["cause"] == "vision"
    assert not model.images and not screen.sent and not t["events"]


def test_new_overlay_scroll_and_navigation_reset_focus_even_on_identical_pixels(
    tmp_path,
):
    async def case(url):
        db, published = start(tmp_path, url, steps=1, vision_policy="limited-v1")
        async with Browser(db, db.tasks(published["id"])[0]) as tab:
            await tab.frame()
            initial = tab.scene
            await tab.frame()
            assert tab.scene == initial
            await tab.page.evaluate("document.querySelector('dialog').showModal()")
            assert not await tab.fresh(await tab.frame(observe=False), action())
            assert tab.scene == initial
            await tab.frame()
            assert tab.scene != initial
            last = tab.scene
            for operation in [
                "document.querySelector('dialog').close()",
                "window.scrollTo(0,80)",
                "location.hash='chapter'",
            ]:
                await tab.page.evaluate(operation)
                await tab.frame()
                assert tab.scene != last
                last = tab.scene

    with page_server(
        "<dialog style='opacity:0;width:95vw;height:95vh'></dialog><div style='height:200vh'></div>"
    ) as url:
        asyncio.run(case(url))


def test_blinking_hint_preserves_focus_and_budget_but_not_permission_to_click(tmp_path):
    from unknownplayer.vision import MAX_LOOKS, Gaze

    async def case(url):
        db, published = start(tmp_path, url, vision_policy="limited-v1")
        async with Browser(db, db.tasks(published["id"])[0]) as tab:
            gaze = Gaze("hint", 50)
            point = (0.12, 0.9)
            allowed, focused = [], []
            for i in range(12):
                # Toggle between frames instead of relying on the host clock.
                await tab.page.evaluate("hide => hint.hidden = hide", i % 2 == 0)
                view = gaze.observe(await tab.frame(), tab.redactions, tab.scene)
                if i in (1, 2):
                    focused.append(view.continuous and view.contains(*point))
                allowed.append(view.looks < MAX_LOOKS)
                kind = "look" if allowed[-1] else "wait"
                gaze.commit(view, {"kind": kind, "x": point[0], "y": point[1]})
            assert allowed == [True, True] + [False] * 10
            assert focused == [True, True]

            # A small, transparent overlay can still intercept an actual input.
            before = await tab.frame()
            await tab.page.evaluate("shield.hidden = false")
            assert not await tab.fresh(before, action(kind="click", x=0.5, y=0.5))
            drag = action(kind="drag", x=0.1, y=0.1, end_x=0.5, end_y=0.5)
            assert not await tab.fresh(before, drag)
            await tab.frame()
            initial = tab.scene
            await tab.page.evaluate("shield.style.inset = '0'")
            await tab.frame()
            assert tab.scene != initial

    with page_server(
        "<div id=hint style='position:fixed;top:4px;left:4px;font-size:10px'>+1</div>"
        "<div id=shield hidden style='position:fixed;inset:48%'></div>"
    ) as url:
        asyncio.run(case(url))


def test_click_through_toast_does_not_reset_a_look_but_modal_still_does(tmp_path):
    async def case(url):
        db, published = start(tmp_path, url, vision_policy="limited-v1")
        async with Browser(db, db.tasks(published["id"])[0]) as tab:
            before = await tab.frame()
            scene, layout = tab.scene, tab.layout
            await tab.page.evaluate("toast.hidden=false")
            assert await tab.fresh(before, action())
            await tab.page.evaluate("""toast.innerHTML =
                '<span style="position:absolute;inset:48%;pointer-events:auto"></span>'""")
            assert not await tab.fresh(before, action())
            await tab.frame()
            assert tab.scene == scene and tab.layout == layout
            await tab.page.evaluate("toast.hidden=true")
            await tab.frame()
            assert tab.scene == scene
            await tab.page.evaluate(
                "toast.setAttribute('role','dialog');toast.hidden=false"
            )
            await tab.frame()
            assert tab.scene != scene and tab.layout == layout
            # Scrolling inside a nested panel can move a label even when the
            # window's scroll position didn't change.
            prior_scene = tab.scene
            await tab.page.evaluate("pane.scrollTop=80")
            await tab.page.wait_for_function("pane.scrollTop===80")
            await tab.frame()
            assert tab.layout != layout and tab.scene == prior_scene

    with page_server(
        "<div id=toast hidden style='position:fixed;inset:0;pointer-events:none'>+1</div>"
        "<div id=pane style='overflow:auto;height:35px'><p style='height:200px'>A</p></div>"
    ) as url:
        asyncio.run(case(url))


@pytest.mark.parametrize("policy", ["full", "limited-v1"])
def test_inner_scroll_only_invalidates_an_input_that_hits_the_scroller(
    tmp_path, policy
):
    async def case(url):
        db, published = start(tmp_path, url, vision_policy=policy)
        async with Browser(db, db.tasks(published["id"])[0]) as tab:
            before = await tab.frame()
            # Identical controls slide into place. Pixel comparison alone would
            # allow the wrong row. The button in the lower half never moved.
            await tab.page.evaluate("pane.scrollTop=50")
            await tab.page.wait_for_function("window.didScroll")
            other = action(kind="click", x=0.5, y=0.7)
            assert await tab.fresh(before, other)
            assert not await tab.fresh(before, action(kind="click", x=0.2, y=0.05))
            assert not await tab.fresh(
                before, action(kind="drag", x=0.5, y=0.7, end_x=0.2, end_y=0.05)
            )
            # A redraw can replace the scrolled list with identical HTML
            # before the decision returns. Its old hit area is still stale.
            await tab.page.evaluate("pane.replaceWith(pane.cloneNode(true))")
            assert not await tab.fresh(before, action(kind="click", x=0.2, y=0.05))
            assert await tab.fresh(before, other)
            await tab.frame()
            assert tab.scroll_regions == [[0, 0, 220, 100]]
            stable = await tab.frame()
            assert not tab.scroll_regions
            assert await tab.fresh(stable, action(kind="click", x=0.2, y=0.05))
            await tab.page.evaluate("window.scrollTo(0,40)")
            await tab.page.wait_for_function("window.scrollY===40")
            assert not await tab.fresh(stable, other)

    with page_server(
        "<style>body{margin:0;height:200vh}#pane button{width:180px!important;height:50px!important;display:block}</style>"
        "<div id=pane style='position:absolute;left:0;top:0;width:220px;height:100px;overflow:auto'>"
        + "<button><span>领取</span></button>" * 6
        + "</div><script>pane.onscroll=()=>window.didScroll=true</script>"
    ) as url:
        asyncio.run(case(url))


def test_look_exactly_fits_the_last_third_of_a_second(tmp_path):
    db = Store(tmp_path)
    db.publish(plan(steps=2, vision_policy="limited-v1"), "p")
    task = db.tasks()[0]
    task["seconds"] = task["minutes"] * 60 - 0.33
    with db.tx():
        db.put("task", task)
    model = Script([dict(kind="look")])
    asyncio.run(Worker(db, model, adapter=Screen).tick())
    t = db.tasks()[0]
    assert t["state"] == "done" and len(model.images) == 1
    assert len(t["events"]) == 1 and t["events"][0]["played"] == 0.33
    assert t["seconds"] == task["minutes"] * 60


def test_outside_nickname_is_rejected_without_probing_for_a_field(tmp_path):
    class NoField(Screen):
        async def check(self, a):
            raise Unavailable("device", "未命中可用的昵称框")

    task, screen, _ = run(tmp_path, [dict(kind="nickname", x=0, y=0)], adapter=NoField)
    assert task["state"] == "done" and not screen.sent
    assert task["rejections"][0]["reason"] == "精细操作落点在清晰区外"


def test_real_local_page_accepts_peripheral_click_and_look_causes_no_input(tmp_path):
    class PeripheralClick(Script):
        async def decide(self, t, image):
            if not t["events"]:
                # The fixture button fills this grid. Select a point strictly
                # outside the actual ellipses, including their feather.
                v = t["decision_view"]
                w, h = v["size"]
                for y in range(30, h - 50, 30):
                    for x in range(30, w - 50, 30):
                        if all(
                            ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 > 1.5
                            for cx, cy, rx, ry in v["regions"]
                        ):
                            self.point = [x, y]
                            return action(kind="click", x=x / w, y=y / h)
                raise AssertionError("expected a peripheral point")
            return await super().decide(t, image)

    async def case(url):
        db, published = start(tmp_path, url, steps=2, vision_policy="limited-v1")
        model = PeripheralClick([dict(kind="look", x=0.5, y=0.5)])
        assert await Worker(db, model).tick()
        t = db.tasks(published["id"])[0]
        assert t["state"] == "done", t["message"]
        assert t["events"][0]["outside_clear"] and not t["events"][1]["input_sent"]
        import json

        state = json.loads((tmp_path / "sessions" / (t["id"] + ".json")).read_text())
        stored = {
            row["name"]: row["value"] for row in state["origins"][0]["localStorage"]
        }
        assert stored["n"] == "1" and json.loads(stored["point"]) == model.point
        assert t["events"][1]["played"] == 0.33

    with page_server(
        "<script>document.onclick=e=>localStorage.point=JSON.stringify([e.clientX,e.clientY])</script>"
    ) as url:
        asyncio.run(case(url))


def response(kind, verdict, **overrides):
    return FeedbackDecision(
        **action(kind=kind, last_result=verdict, **overrides).model_dump(),
        scene="入口",
        prior_result="unmet" if verdict == "没反应" else "unknown",
        prior_evidence="按钮仍在原位" if verdict == "没反应" else "",
        progress="same",
        memory_status="hypothesis",
        memory_revises=0,
        memory_used=0,
    )


@pytest.mark.parametrize("count", [0, 1, 2])
@pytest.mark.parametrize("policy", ["classic", "feedback-v1"])
def test_one_verdict_for_latest_input_across_looks(tmp_path, count, policy):
    def decide(kind, verdict):
        if policy == "classic":
            return dict(kind=kind, last_result=verdict)
        return response(kind, verdict)

    rows = [
        decide("click", "无"),
        *[decide("look", "不确定") for _ in range(count)],
        decide("wait", "没反应"),
        decide("stop", "没反应"),
    ]
    t, _, model = run(tmp_path, rows, player_policy=policy)
    assert t["state"] == "done", t["message"]
    assert model.contexts[-2]["previous"]["event"] == 1
    assert model.contexts[-1]["previous"] is None
    charges = [
        (e["seq"], c["points"])
        for e in ledger(t)["steps"]
        for c in e["changes"]
        if "没反应" in c["reason"]
    ]
    assert charges == [(count + 2, -1)]
    assert t["events"][-2]["response_to"] == t["events"][0]["id"]
    if policy == "feedback-v1":
        events = list(public_events(t))
        assert events[0]["assessment"] == "assessed"
        assert events[-2]["feedback"]["event_id"] == events[0]["id"]
        assert sum("feedback" in e for e in events) == 1
        stats = segment_stats(t)["feedback"]
        assert stats["unmet"] == stats["opportunities"] == stats["assessed"] == 1


def test_settled_look_is_not_counted_twice_and_unchanged_full_pixels_cannot_settle_unknown(
    tmp_path,
):
    t, _, _ = run(
        tmp_path,
        [
            response("click", "无"),
            response("look", "没反应"),
            response("look", "没反应", gain="大进展", issue="游戏阻碍"),
            response("click", "没反应"),
            response("stop", "不确定"),
        ],
    )
    assert t["state"] == "done"
    assert ledger(t)["left"] == 11
    assert [e["response_to"] for e in t["events"] if e.get("response_to")] == [
        t["events"][0]["id"]
    ]
    stats = segment_stats(t)["feedback"]
    assert stats["unmet"] == 1 and stats["unknown"] == 1 and stats["opportunities"] == 2
    t["events"][1]["feedback"]["event_id"] = "somebody_else"
    assert not list(public_events(t))[1].get("feedback")
    assert segment_stats(t)["feedback"]["unmet"] == 0


def test_new_scene_drops_old_points_without_losing_action_history(tmp_path):
    task, _, model = run(
        tmp_path,
        [dict(kind="click", x=0.3, y=0.4), dict(kind="scroll"), dict(kind="wait")],
    )
    assert model.contexts[1]["recent"][0]["x"] == 0.3
    after = model.contexts[2]
    assert [r["kind"] for r in after["recent"]] == ["click", "scroll"]
    assert all("x" not in r and "y" not in r for r in after["recent"])
    assert after["previous"]["event"] == 2
    task["stale"] = 2
    assert "unsent_changes" not in player_context(task)


@pytest.mark.parametrize("policy", ["classic", "feedback-v1"])
def test_precise_memory_without_a_visible_source_remains_a_guess(tmp_path, policy):
    def step(seen):
        fields = dict(kind="wait", observation=seen, memory="库存 73")
        if policy == "classic":
            return fields
        return response("wait", "无", observation=seen, memory="库存 73").model_copy(
            update={"memory_status": "supported"}
        )

    task, _, model = run(
        tmp_path,
        [step("数字看不清，像 173"), step("库存显示 73"), dict(kind="stop")],
        player_policy=policy,
    )
    assert model.contexts[1]["memory"][0]["status"] == "hypothesis"
    assert task["events"][0]["memory_status"] == "hypothesis"
    if policy == "feedback-v1":
        assert task["memory"][1]["status"] == "supported"


def test_expired_look_does_not_commit_or_replay_and_duplicate_receipt_is_refused(
    tmp_path,
):
    from unknownplayer.store import Conflict

    db = Store(tmp_path)
    db.publish(plan(steps=1, vision_policy="limited-v1"), "expire")

    class Expire(Screen):
        async def checkpoint(self):
            with db.tx():
                saved = db.tasks()[0]
                assert saved["pending"]["observation_only"]
                saved["lease"]["expires"] = 1
                db.put("task", saved)

    before = Script([dict(kind="look", x=0, y=0)])
    asyncio.run(Worker(db, before, adapter=Expire).tick())
    interrupted = db.tasks()[0]
    assert interrupted["state"] == "blocked"
    assert (
        not interrupted["events"]
        and not interrupted["memory"]
        and interrupted["seconds"] == 0
    )
    db.control(interrupted["id"], "resume")
    model = Script([dict(kind="look", x=0.7, y=0.8)])
    receipts = []
    commit = db.receipt

    def twice(task, key):
        commit(task, key)
        with pytest.raises(Conflict):
            commit(task, key)
        receipts.append(key)

    db.receipt = twice
    asyncio.run(Worker(db, model, adapter=Screen).tick())
    done = db.tasks()[0]
    assert done["state"] == "done" and done["seconds"] == 0.33
    assert (
        len(receipts)
        == len(done["events"])
        == len(model.images)
        == len(done["memory"])
        == 1
    )
    assert done["unused_views"][0]["file"] == before.images[0][0]
    assert done["events"][0]["vision"]["file"] != before.images[0][0]
    assert done["events"][0]["vision"]["regions"][0][:2] != [0, 0]


@pytest.mark.parametrize("policy", ["classic", "feedback-v1"])
def test_dual_unlimited_pause_is_consecutive_and_manual_resume_clears_streak(
    tmp_path, policy
):
    db = Store(tmp_path)
    db.publish(
        plan(
            steps=None,
            unlimited_time=True,
            vision_policy="limited-v1",
            player_policy=policy,
        ),
        "p",
    )
    reject = dict(kind="click", label="受保护")
    model = Script(
        [
            reject,
            reject,
            dict(kind="look"),
            reject,
            reject,
            reject,
            reject,
            dict(kind="stop"),
        ]
    )
    worker = Worker(db, model, adapter=Screen)
    asyncio.run(worker.tick())
    t = db.tasks()[0]
    assert t["state"] == "paused" and t["cause"] == "consecutive_skips"
    assert len(model.images) == 6 and t["skipped_count"] == 5 and t["seconds"] == 15.33
    db.control(t["id"], "resume")
    asyncio.run(worker.tick())
    t = db.tasks()[0]
    assert t["state"] == "done" and t["skipped_count"] == 6 and len(model.images) == 8
    assert model.contexts[6]["skipped"] is None
    assert model.contexts[7]["skipped"]["count"] == 1
    assert [e["kind"] for e in t["events"]] == ["look", "stop"]


def test_redaction_in_both_images_and_freshness_at_both_drag_endpoints(tmp_path):
    import io

    from PIL import Image

    from unknownplayer.vision import Gaze

    async def case(url):
        db, published = start(tmp_path, url, vision_policy="limited-v1")
        task = db.tasks(published["id"])[0]
        task["build"]["masks"] = [[0.05, 0.05, 0.15, 0.15]]
        async with Browser(db, task) as tab:
            await tab.page.set_content("""<style>body{margin:0}
              input,div{position:absolute;left:40%;top:45%;width:20%;height:10%}</style>
              <input readonly value="8471">""")
            full = await tab.frame()
            rendered = Gaze("protected", 90).observe(full, tab.redactions, tab.scene)
            for data in (full, rendered.png):
                pic = Image.open(io.BytesIO(data))
                for p in ((0.1, 0.1), (0.5, 0.5)):
                    assert pic.getpixel(tab.coords(*p))[:3] == (38, 51, 64)
            for a in (action(), action(kind="scroll", x=0.1, y=0.1)):
                with pytest.raises(Unavailable, match="遮罩"):
                    await tab.check(a)
            await tab.page.set_content(
                "<div id=target style='position:absolute;left:70%;top:70%;width:20%;height:20%'></div>"
            )
            old = await tab.frame()
            drag = action(kind="drag", x=0.25, y=0.3, end_x=0.8, end_y=0.8)
            assert await tab.fresh(old, drag)
            await tab.page.evaluate(
                "document.getElementById('target').style.background='black'"
            )
            assert not await tab.fresh(old, drag)

    with page_server() as url:
        asyncio.run(case(url))


def test_focused_look_does_not_waive_payment_account_and_external_guards(tmp_path):
    async def case(url):
        db, published = start(tmp_path, url, steps=5, vision_policy="limited-v1")
        rows = [dict(kind="click", x=0.5, y=0.5)]
        for x in (0.18, 0.82):
            rows.extend([dict(kind="look", x=x, y=0.5), dict(kind="click", x=x, y=0.5)])
        model = Script(rows)
        await Worker(db, model).tick()
        task = db.tasks(published["id"])[0]
        assert task["state"] == "done", task["message"]
        assert [e["kind"] for e in task["events"]] == ["look"] * 2
        assert task["skipped_count"] == 3 and all(
            not r["input_sent"] for r in task["rejections"]
        )
        assert segment_stats(task)["inputs"] == 0

    extra = """<style>body > button{display:none}section{position:fixed;inset:0;display:flex}
      section>*{width:33%;height:100%;display:block}</style>
      <section><button>确认充值</button><input type=password><a href="https://example.invalid/">离开</a></section>"""
    with page_server(extra) as url:
        asyncio.run(case(url))


@pytest.mark.parametrize(
    "script, allowed",
    [
        ("fight.style.background='#fff'", True),
        ("fight.style.background='#fff';room.querySelector('b').innerText='演武场 2'", False),
        ("fight.style.background='#fff';room.querySelector('b').innerText='拆除'", False),
        ("fight.style.background='#fff';room.ariaDisabled='true'", False),
        ("fight.style.background='#fff';room.style.left='60px'", False),
        ("fight.style.background='#fff';room.replaceWith(room.cloneNode(true))", False),
        ("fight.style.background='#fff';room.querySelector('b').innerText=''", False),
        ("fight.style.background='#fff';lid.hidden=false", False),
        ("plain.style.background='#fff';room.remove()", False),
        ("fight.style.background='#fff';room.dataset.room='2'", False),
        ("fight.style.background='#fff';room.ariaLabel='拆除'", False),
        ("fight.style.background='#fff';room.href='#b'", False),
        # Something was over it when the player looked, so they meant that instead.
        ("cover.remove()", False),
        ("cover.style.zIndex=-1", False),
    ],
)
def test_animation_inside_a_button_does_not_stop_a_tap_on_it(tmp_path, script, allowed):
    async def case(url):
        db, published = start(tmp_path, url)
        async with Browser(db, db.tasks(published["id"])[0]) as tab:
            if "cover" in script:
                await tab.page.evaluate("cover.hidden=false")
            before = await tab.frame()
            await tab.page.evaluate(f"()=>{{{script}}}")
            tap = action(kind="click", x=0.25, y=0.15)
            after = await tab.frame(observe=False)
            assert change(before, after, (tap.x, tap.y)) >= 0.125
            assert await tab.fresh(before, tap) is allowed

    with page_server(
        "<div id=plain style='position:absolute;left:0;top:0;width:200px;height:200px;background:#000'></div>"
        "<a id=room href='#a' data-room=1 style='position:absolute;left:20px;top:40px;width:160px;height:140px;background:none;border:0'>"
        "<b style='position:absolute;left:0;top:0;color:#888'>演武场 1</b>"
        "<i id=fight style='position:absolute;inset:30px 10px;background:#000'></i></a>"
        "<button id=cover hidden style='position:absolute;left:0;top:0;width:200px;height:200px;background:#fff'>查看地图</button>"
        "<div id=lid hidden style='position:absolute;left:0;top:0;width:200px;height:200px;background:#fff'></div>"
    ) as url:
        asyncio.run(case(url))
