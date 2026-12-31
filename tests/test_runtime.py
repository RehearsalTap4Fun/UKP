import asyncio
import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from unknownplayer.analysis import comparison, validate_report
from unknownplayer.gateway import Unavailable, player_context
from unknownplayer.schema import Action, Plan, Project
from unknownplayer.store import Store
from unknownplayer.web import Browser
from unknownplayer.worker import Worker


@contextmanager
def page_server(extra_html=""):
    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"""<button style='width:95vw;height:95vh;background:#ffcc66'
             onclick="localStorage.n= +localStorage.n + 1; show()">Start</button>
             <script>localStorage.n ||= 0; function show(){const b=document.querySelector('button');
             if(+localStorage.n){b.innerText='Done '+localStorage.n;b.style.background='#117766'}}
             show()</script>""")
            self.wfile.write(extra_html.encode("utf8"))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def action(**kw):
    return Action(
        **{
            **dict(
                kind="click",
                x=0.5,
                y=0.5,
                end_x=0,
                end_y=0,
                label="开始",
                observation="起始页",
                reason="想探索",
                expected="进入游戏",
                emotion="好奇",
                memory="发现入口",
                exit_intent=False,
                issue="无",
                diary="我想试一试",
            ),
            **kw,
        }
    )


class Fake:
    async def decide(self, task, image):
        return action()

    async def analyze(self, task, plan, images):
        return dict(
            summary="看到了入口",
            scores=[dict(name="交互体验", score=4, reason="点击后有变化", event=1)],
            findings=[],
            goal_met=False,
            goal_event=0,
            coverage="初见",
        )


def start(tmp, url, *, steps=1, **settings):
    db = Store(tmp)
    p = db.set_project(
        Project(name="试点", url=url, version="1", policy="public", safe=True)
    )
    plan = db.publish(
        Plan(
            title="验证",
            project=p["id"],
            players=[x for x in db.all("player") if x.get("project") == p["id"]][:2],
            steps=steps,
            **settings,
        ),
        "one",
    )
    return db, plan


@pytest.mark.parametrize(
    "unlimited_time, steps, first_action, finish",
    [
        (True, None, "stop", "玩家主动结束"),
        (True, None, "abandon", "主动弃游"),
        (True, 1, "stop", "达到步数上限"),
        (False, None, "stop", "请求核对目标"),
    ],
)
def test_target_honors_player_exit_only_without_limits(
    tmp_path, unlimited_time, steps, first_action, finish
):
    class Leaving(Fake):
        async def decide(self, task, image):
            return action(kind="complete" if task["events"] else first_action)

    async def case(url):
        db, plan = start(
            tmp_path,
            url,
            mode="target",
            goal="完成挑战",
            steps=steps,
            unlimited_time=unlimited_time,
        )
        await Worker(db, Leaving()).tick()
        t = db.tasks(plan["id"])[0]
        assert t["state"] == "done", t["message"]
        assert t["finish"] == finish
        assert t["first_intent"] == 1
        allowed = unlimited_time and steps is None
        assert player_context(t)["clock"]["can_end_early"] is allowed
        assert t["events"][0]["kind"] == (first_action if allowed else "wait")
        assert t["report"]["goal_met"] is False

    with page_server() as url:
        asyncio.run(case(url))


def test_input_is_not_sent_once_thinking_uses_up_the_session(tmp_path):
    class Delayed(Fake):
        async def decide(self, task, image):
            await asyncio.sleep(0.13)
            return action()

    async def case(url):
        db, plan = start(tmp_path, url, minutes=1)
        t = db.tasks(plan["id"])[0]
        t["seconds"] = 59.9
        with db.tx():
            db.put("task", t)
        await Worker(db, Delayed()).tick()
        saved = db.get(t["id"])
        assert saved["finish"] == "达到计划时长" and saved["state"] == "done"
        assert saved["events"] == [] and saved["memory"] == []
        assert saved["first_intent"] is None and saved["pending"] is None
        assert saved["cutoff_ms"] >= 100 and saved["seconds"] == 62.9
        assert saved["report"]["reviewed"] == []

    with page_server() as url:
        asyncio.run(case(url))


def test_feedback_link_revision_and_timing_are_persisted_once_per_receipt(tmp_path):
    from unknownplayer.gateway import Subscription

    class Trial(Subscription):
        calls = 0

        async def infer(self, prompt, shape, images=(), *, project, kind, task):
            if kind == "report":
                return dict(summary="测试", scores=[], findings=[])
            self.calls += 1
            assert len(images) == 1
            if "prior_result" not in shape["properties"]:
                return action().model_dump()
            return dict(
                **action(
                    memory=["按钮消失", "按钮保留", ""][self.calls - 1]
                ).model_dump(),
                scene="入口",
                prior_result="unmet" if self.calls == 2 else "unknown",
                prior_evidence="按钮仍然在" if self.calls == 2 else "",
                progress="unknown",
                memory_status="hypothesis" if self.calls == 1 else "supported",
                memory_revises=1 if self.calls == 2 else 0,
                memory_used=2 if self.calls == 3 else 0,
            )

    async def case(url):
        db, plan = start(tmp_path, url, steps=3)
        model = Trial(db)
        await Worker(db, model).tick()
        t = db.tasks(plan["id"])[0]
        assert t["state"] == "done", t["message"]
        first, second, third = t["events"]
        assert model.calls == 3 and first.get("feedback") is None
        assert second.get("feedback", {}).get("event_id") == first["id"]
        assert second["feedback"]["result"] == "unmet"
        assert second["recalled"] == [1] and third["recalled"] == [2]
        assert third["memory_used"] == 2
        assert t["recall_stats"] == {"2": {"count": 1, "last_used": 3}}
        assert third["feedback"]["event"] == 2
        assert third["feedback"]["result"] == "unknown"
        assert third["outcome"] == "observed"
        assert second["timing_ms"]["execution"] >= 800
        assert 800 <= second["timing_ms"]["settle"] <= second["timing_ms"]["execution"]
        assert second["timing_ms"]["inference"] >= 0
        assert second["timing_ms"]["simulated"] is None
        assert first["input_sent"]
        assert t["memory"][0]["text"] == "按钮消失"
        assert t["memory"][1]["supersedes"] == 1
        assert t["memory"][1]["version"] == 2
        assert t["memory"][1]["source_id"] == second["id"]
        assert t["memory"][1]["belief_id"] == t["memory"][0]["belief_id"]
        active = player_context(t)["memory"]
        assert [r["text"] for r in active] == ["按钮保留"]
        assert active[0]["use_count"] == 1
        assert db.tasks(plan["id"])[1]["memory"] == []

    with page_server() as url:
        asyncio.run(case(url))


def test_browser_end_to_end(tmp_path):
    async def case(url):
        db, plan = start(tmp_path, url)
        w = Worker(db, Fake())
        for _ in range(2):
            await w.tick()
        tasks = db.tasks(plan["id"])
        for t in tasks:
            assert t["state"] == "done", t["message"]
            assert t["memory"] and len(t["events"]) == 1
            e = t["events"][0]
            assert e["before"] != e["after"] and e["changed"]
            assert (e["device"], e["project"], e["player"]) == (
                "pc:local",
                t["project"],
                t["player"]["id"],
            )
            assert t["report"]["scores"][0]["score"] == 4
        assert comparison(tasks)["count"] == 2
        assert comparison(tasks)["scores"][0]["n"] == 2
        async with Browser(db, tasks[0]) as tab:
            assert await tab.page.locator("button").inner_text() == "Done 1"
            old = await tab.frame()
            await tab.page.locator("button").evaluate("b=>b.style.background='blue'")
            assert not await tab.fresh(old, action())
            # Waiting is an observation, even if a battle ended during inference.
            assert await tab.fresh(old, action(kind="wait"))
            await tab.send(action(kind="wait"))
            assert await tab.page.locator("button").inner_text() == "Done 1"
            await tab.page.locator("button").evaluate("b=>b.innerText='支付确认'")
            with pytest.raises(Unavailable):
                await tab.check(action())

    with page_server() as url:
        asyncio.run(case(url))


def test_parallel_browsers_resume_one_player_without_replaying_others(tmp_path):
    async def case(url):
        db, plan = start(tmp_path, url, steps=2)
        db.publish(
            Plan(
                title="不限时",
                project=plan["project"],
                players=[
                    p for p in db.all("player") if p.get("project") == plan["project"]
                ][2:],
                unlimited_time=True,
                steps=2,
            ),
            "parallel",
        )
        first, *others = [t["id"] for t in db.tasks()]
        waiting = set()
        release = asyncio.Event()

        class Coordinated(Fake):
            async def decide(self, task, image):
                if task["events"]:
                    waiting.add(task["id"])
                    await release.wait()
                return action(memory=task["player"]["name"])

        async def until(condition):
            while not condition():
                await asyncio.sleep(0.05)

        worker = Worker(db, Coordinated())
        loop = asyncio.create_task(worker.run())
        try:
            await asyncio.wait_for(until(lambda: len(waiting) == 5), 40)
            assert set(worker.live) == waiting
            old = db.get(first)["events"][0]
            db.control(first, "pause")
            await asyncio.wait_for(
                until(lambda: db.get(first)["state"] == "paused"), 10
            )
            assert set(worker.live) == set(others)
            release.set()
            db.control(first, "resume")
            await asyncio.wait_for(
                until(lambda: all(t["state"] == "done" for t in db.tasks())), 35
            )
            assert db.get(first)["events"][0] == old
            for t in db.tasks():
                assert [e["seq"] for e in t["events"]] == [1, 2]
                assert t["attempt"] == (2 if t["id"] == first else 1)
                assert [m["text"] for m in t["memory"]] == [t["player"]["name"]] * 2
                path = tmp_path / "sessions" / (t["id"] + ".json")
                state = json.loads(path.read_text(encoding="utf8"))
                assert state["origins"][0]["localStorage"] == [
                    {"name": "n", "value": "2"}
                ]
        finally:
            worker.stopping = True
            release.set()
            await loop

    with page_server() as url:
        asyncio.run(case(url))


def test_game_actions_and_real_payment_boundaries(tmp_path):
    async def case(url):
        db, plan = start(tmp_path, url)
        async with Browser(db, db.tasks(plan["id"])[0]) as tab:
            button = tab.page.locator("button")
            for text in (
                "购买英魂精粹",
                "向玩家挂单出售材料",
                "支付327金币购买玩家装备",
                "确认重置天赋",
                "删除过期邮件",
                "Buy now",
            ):
                await button.evaluate("(b,text)=>b.innerText=text", text)
                await tab.check(action(label=text))
            await tab.send(action())
            assert await button.inner_text() == "Done 1"

            # The same-origin game shop can also use a purchase API.
            async def reachable(path):
                return await tab.page.evaluate(
                    "path=>fetch(path).then(r=>r.ok,()=>false)", path
                )

            assert await reachable("/game/purchase")
            assert not await reachable("/checkout")
            assert not await reachable("/api/pay/order")
            for label, text in (
                ("输入验证码", "确认"),
                ("购买金币", "微信支付 6 元"),
                ("充值", "确认"),
                ("购买礼包", "¥6.00"),
                ("重置账号密码", "重置"),
            ):
                await button.evaluate("(b,text)=>b.innerText=text", text)
                with pytest.raises(Unavailable):
                    await tab.check(action(label=label))

    with page_server() as url:
        asyncio.run(case(url))


def test_protected_controls_stay_off_limits_with_innocent_labels(tmp_path):
    async def case(url):
        db, plan = start(tmp_path, url)
        async with Browser(db, db.tasks(plan["id"])[0]) as tab:
            for control in (
                '<a href="https://example.org/shop">商店</a>',
                '<a href="/payment">购买</a>',
                '<a href="/receipt" download>记录</a>',
                '<input type="password">',
                '<input autocomplete="one-time-code">',
                "<button>输入Token</button>",
            ):
                await tab.page.set_content(
                    "<style>body>*{position:fixed;inset:0}</style>" + control
                )
                with pytest.raises(Unavailable) as rejected:
                    await tab.check(action(label="点击购买"))
                assert rejected.value.cause == "policy"

    with page_server() as url:
        asyncio.run(case(url))


def test_skipped_actions_use_decisions_without_sending_or_storing_memory(tmp_path):
    class Exploring(Fake):
        async def decide(self, task, image):
            context = player_context(task)
            skipped = context.get("skipped")
            if not skipped:
                return action(label="输入验证码123456", memory="不应保存这条记忆")
            assert not context["recent"] and not context["memory"]
            assert "123456" not in str(context)
            assert skipped["reason"] and skipped["kind"] == "click"
            assert not task["pending"] and task["seconds"] > 0
            if skipped["count"] == 1:
                assert skipped["x"] == 0.5
                return action(label="查看入口", x=0.2, y=0.2)
            assert skipped["count"] == 2 and skipped["x"] == 0.2
            return action(label="购买材料", x=0.8)

    async def case(url):
        db, plan = start(tmp_path, url, steps=3)
        t = db.tasks(plan["id"])[0]
        t["build"]["masks"] = [[0.1, 0.1, 0.3, 0.3]]
        with db.tx():
            db.put("task", t)
        await Worker(db, Exploring()).tick()
        saved = db.get(t["id"])
        assert saved["state"] == "done", saved["message"]
        assert [e["label"] for e in saved["events"]] == ["购买材料"]
        assert saved["skipped_count"] == 2
        assert saved["finish"] == "达到步数上限"
        assert not saved.get("skipped") and not saved["pending"]
        assert "不应保存" not in str(saved)
        async with Browser(db, saved) as tab:
            assert await tab.page.locator("button").inner_text() == "Done 1"

    with page_server() as url:
        asyncio.run(case(url))


@pytest.mark.parametrize("steps, expected", [(3, "done"), (None, "paused")])
def test_three_blocked_decisions_never_request_a_fourth(tmp_path, steps, expected):
    class Blocked(Fake):
        calls = 0

        async def decide(self, task, image):
            self.calls += 1
            if self.calls > 3:
                return action(kind="stop")
            return action(kind="drag", label="确认充值", memory="未发生")

    async def case(url):
        db, plan = start(tmp_path, url, steps=steps, unlimited_time=True)
        model = Blocked()
        await Worker(db, model).tick()
        t = db.tasks(plan["id"])[0]
        assert model.calls == 3
        assert t["state"] == expected and t["skipped_count"] == 3
        assert t["seconds"] == 9 and not t["events"] and not t["memory"]
        assert not t["lease"] and not t["pending"]
        if steps is None:
            db.wake(1e12)
            assert db.get(t["id"])["state"] == "paused"
            db.control(t["id"], "resume")
            assert db.get(t["id"])["skipped_count"] == 3
            assert not db.get(t["id"]).get("skipped")
        else:
            assert t["finish"] == "达到步数上限"

    with page_server() as url:
        asyncio.run(case(url))


def test_skips_still_respect_session_time(tmp_path):
    class NoTimeLeft(Fake):
        async def decide(self, task, image):
            assert not task.get("skipped")
            return action(label="确认充值")

    async def case(url):
        db, plan = start(tmp_path, url, minutes=1)
        t = db.tasks(plan["id"])[0]
        t["seconds"] = 59.999
        with db.tx():
            db.put("task", t)
        await Worker(db, NoTimeLeft()).tick()
        saved = db.get(t["id"])
        assert saved["state"] == "done", saved["message"]
        assert saved["finish"] == "达到计划时长"
        assert not saved["events"] and not saved["pending"]
        assert not saved["report"]["scores"]

    with page_server() as url:
        asyncio.run(case(url))


def test_quota_in_analysis_only_retries_analysis(tmp_path):
    class Quota(Fake):
        async def analyze(self, *args):
            raise Unavailable("quota", "没有可用额度")

    async def case(url):
        db, plan = start(tmp_path, url)
        await Worker(db, Quota()).tick()
        t = db.tasks(plan["id"])[0]
        assert (t["state"], t["phase"]) == ("waiting", "analysis")
        original = t["events"]
        db.wake(1e12)
        await Worker(db, Fake()).tick()
        t = db.get(t["id"])
        assert t["state"] == "done" and t["events"] == original
        bad = {**t["report"], "scores": [dict(t["report"]["scores"][0], event=88)]}
        assert not validate_report(t, bad, db.root)["scores"]

    with page_server() as url:
        asyncio.run(case(url))


def test_quota_during_play_and_restore(tmp_path):
    class Once(Fake):
        async def decide(self, *args):
            raise Unavailable("quota", "订阅额度耗尽")

    async def case(url):
        db, plan = start(tmp_path, url)
        await Worker(db, Once()).tick()
        t = db.tasks(plan["id"])[0]
        assert t["state"] == "waiting" and not t["events"]
        assert not db.claim("pc")
        db.wake(1e12)
        await Worker(db, Fake()).tick()
        t = db.get(t["id"])
        assert t["state"] == "done" and len(t["events"]) == 1

    with page_server() as url:
        asyncio.run(case(url))


@pytest.mark.parametrize("same_role", [True, False])
def test_resume_verifies_original_role_before_comparing_scenes(tmp_path, same_role):
    class FirstSession(Fake):
        async def decide(self, task, image):
            if task["events"]:
                raise Unavailable("quota", "订阅额度耗尽")
            return action(kind="nickname", label="取昵称")

    class ReturnToGame(Fake):
        async def decide(self, task, image):
            context = player_context(task)
            assert context["clock"]["resume"]
            assert image.name == "0002-before.png"
            assert image.read_bytes() != (image.parent / "0001-after.png").read_bytes()
            if not context["skipped"]:
                return action(kind="nickname", label="尝试重新创建角色")
            assert context["skipped"]["kind"] == "nickname"
            return action(label="从主页继续")

    # On reload the same user returns to a completely different screen.
    # A different user can have an almost identical screen and even a shared prefix.
    html = """
    <script>
    const button=document.querySelector('button');
    if (!localStorage.hero) {
        document.body.innerHTML='<input style="width:95vw;height:95vh">';
        const field=document.querySelector('input');
        field.oninput=()=>{localStorage.hero=field.value};
    } else {
        button.innerText=localStorage.hero;
    }
    </script>"""
    if not same_role:
        html += """<script>if(localStorage.hero) {
            button.innerText += 'extra';
            button.style.background='white';
        }</script>"""

    async def case(url):
        db, plan = start(tmp_path, url, steps=3)
        await Worker(db, FirstSession()).tick()
        old = db.tasks(plan["id"])[0]
        assert old["state"] == "waiting" and len(old["events"]) == 1
        db.control(old["id"], "resume")
        await Worker(db, ReturnToGame()).tick()
        saved = db.get(old["id"])
        assert saved["events"][0] == old["events"][0]
        if same_role:
            assert saved["state"] == "done", saved["message"]
            assert saved["events"][1]["label"] == "从主页继续"
        else:
            assert saved["state"] == "blocked" and "身份" in saved["message"]
            assert saved["events"] == old["events"]

    with page_server(html) as url:
        asyncio.run(case(url))


def test_sensitive_mask_and_popup(tmp_path):
    async def case(url):
        import io

        from PIL import Image

        db, plan = start(tmp_path, url)
        task = db.tasks(plan["id"])[0]
        task["build"]["masks"] = [[0.1, 0.1, 0.6, 0.6]]
        async with Browser(db, task) as tab:
            pix = Image.open(io.BytesIO(await tab.frame()))
            assert pix.getpixel((100, 100))[:3] == (38, 51, 64)
            with pytest.raises(Unavailable):
                await tab.check(action())
            before = await tab.frame()
            await tab.page.evaluate("""() => { const mask=document.createElement("div");
                mask.style="position:fixed;inset:0;background:rgba(0,0,0,0.01);z-index:15";document.body.append(mask) }""")
            assert not await tab.fresh(before, action(x=0.8, y=0.75))

    with page_server() as url:
        asyncio.run(case(url))


def test_resume_keeps_history_and_stops_at_session_clock(tmp_path):
    class Continuing(Fake):
        async def decide(self, task, image):
            assert len(task["events"]) == 1
            assert image.name == "0002-before.png"
            return action(kind="stop")

    async def case(url):
        db, plan = start(tmp_path, url)
        await Worker(db, Fake()).tick()
        old = db.tasks(plan["id"])[0]
        old["seconds"] = old["player"]["session"] * 60 - 0.1
        with db.tx():
            db.put("task", old)
        db.control(db.tasks(plan["id"])[1]["id"], "cancel")
        next_plan = db.publish(
            Plan(
                title="续玩",
                project=old["project"],
                players=[old["player"]],
                source=plan["id"],
            ),
            "continue",
        )
        await Worker(db, Continuing()).tick()
        current = db.tasks(next_plan["id"])[0]
        assert current["state"] == "done", current["message"]
        assert current["finish"] == "达到计划时长"
        assert current["first_intent"] == 2
        assert len(current["events"]) == 2
        assert current["events"][0] == old["events"][0]
        assert current["events"][1]["kind"] == "wait"
        assert current["events"][1]["requested_kind"] == "stop"
        assert current["events"][1]["forced_reason"] == "resume_until_time"
        assert current["interval_ms"] > 0
        assert current["reopened_at"] >= old["events"][-1]["time"]
        assert db.get(old["id"]) == old
        async with Browser(db, current) as tab:
            assert await tab.page.locator("button").inner_text() == "Done 1"
            assert not await tab.same_player()
            await tab.page.locator("button").evaluate(
                "(el,name)=>el.innerText=name", current["alias"]
            )
            assert await tab.same_player()

    with page_server() as url:
        asyncio.run(case(url))
