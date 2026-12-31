"""Let a person play the same build in a visible window and record what they tapped.

Nothing here reaches a model. No picture, typed text or device detail is kept: only
where and when they tapped, and the wording of the control under the pointer.
See research/quitpoint/human-standard.md for what these records are compared on.
"""

import asyncio
import time
from base64 import b64decode
from contextlib import suppress
from typing import Annotated, Literal

from playwright.async_api import Error, async_playwright
from pydantic import Field

from .fidelity import compare
from .gateway import Unavailable
from .schema import Identity, Name, Record, uid
from .store import FINAL, Conflict, allowed
from .web import TARGET, Browser, change

SETTLE_SECONDS = 0.9  # the same wait as Browser.send before judging a change
EVENTS = 5000
MINUTE = 60


class Invitation(Record):
    project: Identity
    # A code word chosen by the researcher, never a real name.
    person: Name
    group: Literal["tune", "check"] = "tune"
    # Someone who made the game or read a report about it can't stand for a new player.
    insider: bool = False
    minutes: Annotated[int, Field(ge=1, le=120)] = 15


class Remark(Record):
    why: Annotated[str, Field(max_length=300)] = ""


# Runs before the game's own scripts. The person's typing stays inside the page and is
# only used to blank it out of control labels.
WATCH = (
    """(() => {
    const target = """
    + TARGET
    + """;
    const typed = new Set();
    const tell = row => window.upRecord({...row, time: Date.now()});
    const describe = e => {
        const row = target(e);
        for (const name of typed) if (name) row.text = row.text.split(name).join('');
        return row;
    };
    const place = e => ({x: e.clientX/innerWidth, y: e.clientY/innerHeight});
    // Beside a shrunk view there is window left over. A tap there isn't part of the game.
    const inside = e => e.clientX>=0 && e.clientY>=0 && e.clientX<innerWidth && e.clientY<innerHeight;
    let down = null, wheel = 0, filled = null;
    addEventListener('pointerdown', e => {
        if (e.isTrusted && e.button===0 && inside(e)) down = {...place(e), target: describe(e.target), px: [e.clientX, e.clientY]};
    }, true);
    addEventListener('pointerup', e => {
        if (!e.isTrusted || !down) return;
        const {px, ...row} = down;
        down = null;
        const moved = Math.hypot(e.clientX-px[0], e.clientY-px[1]) > 10;
        tell({...row, kind: moved ? 'drag' : 'click'});
    }, true);
    addEventListener('pointercancel', () => { down = null; }, true);
    addEventListener('wheel', e => {
        if (!e.isTrusted || !inside(e)) return;
        const now = Date.now();
        if (now-wheel > 400) tell({...place(e), kind: 'scroll', target: null});
        wheel = now;
    }, {capture: true, passive: true});
    addEventListener('input', e => {
        if (!e.isTrusted || !e.target.matches?.('input,textarea')) return;
        e.target.upTyped && typed.delete(e.target.upTyped);
        typed.add(e.target.upTyped = e.target.value);
        if (filled === e.target) return;
        filled = e.target;
        const b = e.target.getBoundingClientRect();
        tell({x: (b.x+b.width/2)/innerWidth, y: (b.y+b.height/2)/innerHeight,
              kind: 'nickname', target: {text: '', role: 'input', clickable: true}});
    }, true);
    document.addEventListener('visibilitychange', () => tell({kind: document.hidden ? 'away' : 'back'}));
})()"""
)


class Session(Browser):
    """One person at one window. Closing the window is how they leave."""

    def __init__(self, db, project, row):
        self.db, self.row = db, row
        self.build = project
        self.w, self.h = project["width"], project["height"]
        self.frame_data = None
        self.seen = asyncio.Event()
        self.closed = asyncio.Event()
        self.ready = asyncio.Event()
        self.end = "left"
        self.finished = False  # we are closing the browser ourselves
        self.away = 0.0
        self.hidden = None
        self.after = set()

    def broke(self, detail):
        """Losing the page isn't a decision to leave."""
        self.end = "error"
        self.row["detail"] = detail
        self.closed.set()

    def lost(self):
        if not self.finished:
            self.broke("浏览器整个退出，分不清是不是主动离开")

    def clock(self, now):
        idle = now - self.hidden if self.hidden else 0
        return round(max(0, now - self.row["started"] - self.away - idle), 2)

    async def record(self, source, item):
        # Only the page itself speaks for the person, not something embedded in it.
        if source["frame"].parent_frame or not self.ready.is_set():
            return
        now = min(time.time(), float(item["time"]) / 1000)
        kind = item["kind"]
        if kind == "away":
            self.hidden = self.hidden or now
            return
        if self.hidden:
            self.away += max(0, now - self.hidden)
            self.hidden = None
        if kind == "back" or len(self.row["events"]) >= EVENTS:
            return
        # A simulated player taps the box and fills it in one action. So does this.
        last = self.row["events"][-1] if self.row["events"] else None
        if (
            kind == "nickname"
            and last
            and last["kind"] == "click"
            and (last["target"] or {}).get("role") in ("input", "textarea")
        ):
            last["kind"] = kind
            return
        event = dict(
            seq=len(self.row["events"]) + 1,
            kind=kind,
            x=round(min(1, max(0, item["x"])), 4),
            y=round(min(1, max(0, item["y"])), 4),
            at=self.clock(now),
            changed=None,
            target=item["target"],
        )
        self.row["events"].append(event)
        job = asyncio.create_task(self.settle(event, self.frame_data))
        self.after.add(job)
        job.add_done_callback(self.after.discard)

    async def settle(self, event, before):
        # Python 3.10 still has a separate asyncio.TimeoutError.
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self.closed.wait(), SETTLE_SECONDS)
        if before and self.frame_data:
            event["changed"] = change(before, self.frame_data) > 0.003
        self.save()

    def save(self):
        if self.db.find("human", self.row["id"]):
            with self.db.tx():
                self.db.put("human", self.row)

    async def picture(self, cdp, item):
        # Held in memory to tell whether a tap changed anything, never written down.
        self.frame_data = b64decode(item["data"])
        self.seen.set()
        with suppress(Error):
            await cdp.send(
                "Page.screencastFrameAck", {"sessionId": item["sessionId"]}
            )

    async def fit(self, page, cdp):
        """The game always sees its own size. On a short screen the view is shrunk."""
        frame_w, frame_h, room = await page.evaluate(
            "[outerWidth-innerWidth, outerHeight-innerHeight, screen.availHeight]"
        )
        scale = min(1, (room - frame_h) / self.h)
        window = await cdp.send("Browser.getWindowForTarget")
        with suppress(Error):  # headless has no window to size
            await cdp.send(
                "Browser.setWindowBounds",
                {
                    "windowId": window["windowId"],
                    "bounds": {
                        "top": 0,
                        "width": max(500, round(self.w * scale) + frame_w),
                        "height": round(self.h * scale) + frame_h,
                    },
                },
            )
        await cdp.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": self.w,
                "height": self.h,
                "deviceScaleFactor": 0,
                "mobile": False,
                "scale": round(scale, 3),
            },
        )
        self.row["scale"] = round(scale, 3)

    async def play(self, headless=False):
        async with async_playwright() as pw:
            for channel in ("chrome", "msedge", None):
                try:
                    browser = await pw.chromium.launch(
                        channel=channel,
                        headless=headless,
                        args=[f"--window-size={self.w + 16},{self.h + 100}"],
                    )
                    break
                except Error:
                    if channel is None:
                        raise Unavailable(
                            "device", "请安装 Chrome、Edge 或 Playwright Chromium"
                        )
            try:
                context = await browser.new_context(
                    no_viewport=True,
                    locale="zh-CN",
                    accept_downloads=False,
                    service_workers="block",
                    permissions=[],
                )
                await context.route("**/*", self.guard)
                await context.expose_binding("upRecord", self.record)
                await context.add_init_script(WATCH)
                self.page = page = await context.new_page()
                context.on("page", lambda extra: extra.close())
                page.on("close", lambda _: self.closed.set())
                page.on("crash", lambda _: self.broke("页面崩溃"))
                # Closing the window leaves the browser connected, so this is a failure
                # or someone quitting the whole browser: not clearly a decision to leave.
                browser.on("disconnected", lambda _: self.lost())
                cdp = await context.new_cdp_session(page)
                await self.fit(page, cdp)
                response = await page.goto(
                    self.build["url"], wait_until="domcontentloaded", timeout=22000
                )
                if not response or response.status >= 400:
                    raise Unavailable("device", "游戏地址暂时不可用")
                cdp.on(
                    "Page.screencastFrame",
                    lambda item: asyncio.ensure_future(self.picture(cdp, item)),
                )
                await cdp.send(
                    "Page.startScreencast", {"format": "jpeg", "quality": 70}
                )
                # Without a first picture the first tap can't be judged.
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self.seen.wait(), 3)
                self.row.update(started=time.time(), state="playing")
                self.save()
                self.ready.set()
                try:
                    await asyncio.wait_for(
                        self.closed.wait(), self.row["minutes"] * MINUTE
                    )
                except asyncio.TimeoutError:
                    self.end = "limit"
            finally:
                self.row["seconds"] = (
                    self.clock(time.time()) if self.ready.is_set() else 0
                )
                self.closed.set()
                await asyncio.gather(*self.after, return_exceptions=True)
                # When the browser dies the page goes first, by a few milliseconds.
                await asyncio.sleep(0.3)
                self.finished = True
                with suppress(Error):
                    await browser.close()


class Humans:
    """Records of people playing on this computer, one at a time."""

    def __init__(self, db):
        self.db = db
        self.job = self.session = None

    @property
    def busy(self):
        return bool(self.job and not self.job.done())

    def recover(self):
        for row in self.db.all("human"):
            if row["state"] in ("opening", "playing"):
                last = row["events"][-1]["at"] if row["events"] else 0
                with self.db.tx():
                    self.db.put("human", {**row, "state": "error", "seconds": last})

    def view(self, project=None):
        return [
            {
                **{k: v for k, v in row.items() if k != "events"},
                "count": len(row["events"]),
            }
            for row in self.db.all("human")
            if project in (None, row["project"])
        ]

    def newcomers(self, project, version, revision):
        """People whose first ever session was on this build, and how many others."""
        rows = sorted(
            (r for r in self.db.all("human") if r["project"] == project),
            key=lambda r: r["started"],
        )
        first, groups = {}, {}
        insiders = {r["person"] for r in rows if r["insider"]}
        for r in rows:
            first.setdefault(r["person"], (r["version"], r["revision"]))
            groups.setdefault(r["person"], set()).add(r["group"])
        # Checked over every build: tuning on someone's old session counts too.
        if any(len(g) > 1 for g in groups.values()):
            raise Conflict("同一个代号用在了两种用途里，请核对。如果确实是同一个人，验收要另找没参加过的人")
        build = (version, revision)
        here = [r for r in rows if (r["version"], r["revision"]) == build]
        earlier = {r["person"] for r in here if first[r["person"]] != build}
        return [
            {**r, "insider": r["person"] in insiders}
            for r in here
            if r["person"] not in earlier and r["state"] not in ("opening", "playing")
        ], len(earlier)

    def against(self, plan, group):
        """How far the players of one plan are from the people who played its build."""
        tasks = self.db.tasks(plan)
        planned = self.db.find("plan", plan)
        if not tasks or not planned:
            raise Conflict("没有这批 AI 玩家")
        if any(t.get("parent") or t["mode"] != "natural" for t in tasks):
            raise Conflict("只能比较从头开始、自然游玩的任务")
        # Early finishers aren't a fair sample: the slow ones may play differently.
        if any(t["state"] not in FINAL for t in tasks):
            raise Conflict("这批 AI 玩家还没全部玩完")
        # Resuming after an edit to the project moves a task to the new revision.
        build = planned["build"]
        same = (build["version"], build["revision"])
        if any(
            (t["build"]["version"], t["build"]["revision"]) != same
            or any(e.get("revision", same[1]) != same[1] for e in t["events"])
            for t in tasks
        ):
            raise Conflict("这批 AI 玩家中途换过项目版本，不能比较")
        people, earlier = self.newcomers(planned["project"], *same)
        # Both open the game in an empty browser, so both start from nothing.
        result = compare(people, tasks, group=group, same_start=True)
        if earlier:
            result["human"]["excluded"]["earlier"] = earlier
        return result

    def start(self, item, headless=False):
        if self.busy:
            raise Conflict("有人正在试玩，请等这一局结束")
        project = self.db.find("project", item.project)
        if not project or not allowed(project):
            raise Conflict("外发受限或未确认无真实扣款能力")
        if any(
            r["project"] == item.project
            and r["person"] == item.person
            and r["group"] != item.group
            for r in self.db.all("human")
        ):
            raise Conflict("这个代号已用于另一种用途，同一个人不能两边都算")
        row = dict(
            id=uid(),
            source="human",
            **item.model_dump(),
            version=project["version"],
            revision=project["revision"],
            state="opening",
            end=None,
            started=time.time(),
            seconds=0,
            why="",
            events=[],
        )
        with self.db.tx():
            self.db.put("human", row)
        self.session = Session(self.db, project, row)
        self.job = asyncio.create_task(self.run(self.session, headless))
        return row

    async def run(self, session, headless):
        row = session.row
        try:
            await session.play(headless)
            state = "error" if session.end == "error" else "done"
            row.update(state=state, end=session.end)
        except asyncio.CancelledError:
            row.update(state="error", end="error")
            raise
        except (Unavailable, Error) as exc:
            detail = str(exc) if isinstance(exc, Unavailable) else "浏览器意外中断"
            row.update(state="error", end="error", detail=detail)
        finally:
            session.save()

    def remark(self, key, item):
        with self.db.tx():
            row = self.db.find("human", key)
            if not row:
                raise Conflict("没有这条真人记录")
            row["why"] = item.why
            self.db.put("human", row)
        if self.session and self.session.row["id"] == key:
            self.session.row["why"] = item.why
        return row

    async def delete(self, key):
        """Taking back consent removes everything, even during play."""
        with self.db.tx():
            self.db.db.execute(
                "DELETE FROM objects WHERE kind='human' AND id=?", (key,)
            )
        if self.session and self.session.row["id"] == key:
            self.session.closed.set()
            if self.job:
                await asyncio.gather(self.job, return_exceptions=True)

    async def close(self):
        if self.busy:
            self.job.cancel()
            await asyncio.gather(self.job, return_exceptions=True)
