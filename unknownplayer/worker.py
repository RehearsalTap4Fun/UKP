"""Local PC execution adapter. Only commands associated with a current lease can reach the game."""

import asyncio
import logging
import time
from contextlib import suppress
from hashlib import sha256

from playwright.async_api import Error as BrowserError

from . import habits
from .analysis import review_plan, validate_report
from .gateway import Unavailable
from .patience import THINK_SECONDS
from .player_state import apply_observation
from .schema import Action, can_end_early, uid
from .store import FINAL, Conflict
from .vision import LOOK_SECONDS, MAX_LOOKS, Gaze, limited, personal_feedback
from .web import Browser, change

log = logging.getLogger(__name__)


def frame_record(tab, data):
    """Bind a redacted capture to its layout without recording page contents or URLs."""
    record = {
        "digest": sha256(data).hexdigest(),
        "layout": getattr(tab, "layout", None),
        "masks": list(getattr(tab, "redactions", ())),
    }
    if regions := getattr(tab, "scroll_regions", None):
        record["scroll_regions"] = list(regions)
    return record


class Worker:
    def __init__(self, db, model, device="pc:local", adapter=Browser, *, on_final=None):
        self.adapter = adapter
        self.db, self.model, self.device = db, model, device
        self.live = {}
        self.running = {}
        self.stopping = False
        self.on_final = on_final

    async def run(self):
        try:
            while not self.stopping:
                try:
                    self.fill_slots()
                    if not self.running:
                        await asyncio.sleep(1)
                        continue
                    await asyncio.wait(
                        self.running.values(),
                        timeout=1,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for slot, job in list(self.running.items()):
                        if job.done():
                            del self.running[slot]
                            job.result()
                except Exception:
                    log.exception("执行端异常")
                    await asyncio.sleep(3)
        finally:
            for job in self.running.values():
                job.cancel()
            await asyncio.gather(*self.running.values(), return_exceptions=True)
            self.running.clear()

    def fill_slots(self):
        limit = self.db.parallel_limit()
        # Lowering the limit drains existing work without interrupting a browser.
        if len(self.running) >= limit:
            return
        self.db.wake()
        for index in range(1, limit + 1):
            if len(self.running) >= limit:
                break
            slot = f"local:{index}"
            if slot in self.running:
                continue
            task = self.db.claim(self.device, self.adapter.capabilities, slot=slot)
            if not task:
                break
            self.running[slot] = asyncio.create_task(self.process(task))

    async def watch(self, t):
        while True:
            if not self.db.renew(t):
                cur = self.db.get(t["id"])
                # Allow only the in-flight input to settle. No new action may be issued.
                if cur["pending"] and cur["state"] in {"pausing", "cancelling"}:
                    await asyncio.sleep(10)
                return
            await asyncio.sleep(0.6)

    async def tick(self):
        self.db.wake()
        t = self.db.claim(self.device, self.adapter.capabilities)
        if not t:
            return False
        await self.process(t)
        return True

    async def process(self, t):
        watchdog = asyncio.create_task(self.watch(t))
        job = asyncio.create_task(self.execute(t))
        try:
            finished, _ = await asyncio.wait(
                [job, watchdog], return_when=asyncio.FIRST_COMPLETED
            )
            if job in finished:
                await job
        except Conflict:
            pass
        except Unavailable as e:
            if self.db.valid(t):
                delay = e.delay or {"quota": 300, "retry": 45}.get(e.cause, 0)
                self.db.suspend(t, e.cause, str(e), delay)
        except (BrowserError, OSError):
            if self.db.valid(t):
                self.db.suspend(
                    t, "device", "无法访问游戏、保存进度或连接浏览器，请检查环境"
                )
        except Exception:
            log.exception("执行失败")
            if self.db.valid(t):
                self.db.suspend(t, "device", "执行异常，等待复核")
        finally:
            for future in (watchdog, job):
                if not future.done():
                    future.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await future
            self.live.pop(t["id"], None)
            self.db.release(t)
            if self.on_final and self.db.get(t["id"])["state"] in FINAL:
                self.on_final(t["plan"])

    def require(self, t):
        if not self.db.valid(t):
            raise Conflict("任务已停止")

    async def execute(self, t):
        folder = self.db.root / "frames" / t["id"]
        folder.mkdir(parents=True, exist_ok=True)
        if t["pending"] and t["pending"].get("observation_only"):
            # A missing observation receipt can never hide an in-flight click.
            t["pending"] = None
            self.db.save(t)
        if t["pending"]:
            raise Unavailable(
                "ambiguous", "上次输入的回执缺失，为避免重放，需终止并另建任务"
            )
        if t["phase"] == "play":
            async with self.adapter(self.db, t) as tab:
                await self.play(t, tab, folder)
        self.require(t)
        manifest = review_plan(t, folder)
        selected = [folder / name for name in manifest["frames"]]
        review_task = {**t, "review": manifest}
        report = await self.model.analyze(
            review_task, self.db.find("plan", t["plan"]), selected
        )
        t["model"] = review_task["model"]
        t["review"] = manifest
        self.require(t)
        t.update(
            report=validate_report(t, report, self.db.root),
            state="done",
            message="个人报告已生成",
        )
        self.db.save(t)

    async def live_view(self, tab, key):
        while True:
            await asyncio.sleep(1.2)
            self.live[key] = (await tab.frame(observe=False), time.time())

    @staticmethod
    def finish_reason(t, kind, seq):
        if not t.get("prior_steps"):
            reason = {
                "stop": "玩家主动结束",
                "abandon": "主动弃游",
                "complete": "请求核对目标",
            }.get(kind)
            if reason:
                return reason
        if t["minutes"] is not None and t["seconds"] >= t["minutes"] * 60:
            return "达到计划时长"
        # Rejected decisions consume budget but never get an input or event number.
        decisions = seq + t.get("skipped_count", 0)
        if t["max_steps"] is not None and decisions >= t["max_steps"]:
            return "达到步数上限"
        return None

    def skip_action(self, t, action, reason, started):
        # Nothing was sent. Keep only enough feedback for the next decision,
        # without copying sensitive text or creating a gameplay event.
        t["skipped"] = {
            "kind": action.kind,
            "x": action.x,
            "y": action.y,
            "reason": reason,
            "count": t.get("skipped", {}).get("count", 0) + 1,
        }
        rejected = dict(
            kind=action.kind,
            x=action.x,
            y=action.y,
            reason=reason,
            attempt=t["attempt"],
            input_sent=False,
            decision=len(t["events"])
            - t.get("prior_steps", 0)
            + t.get("skipped_count", 0)
            + 1,
        )
        if action.kind == "drag":
            rejected.update(end_x=action.end_x, end_y=action.end_y)
        if t.get("decision_view"):
            rejected["vision"] = t.pop("decision_view")
        t.setdefault("rejections", []).append(rejected)
        elapsed = time.monotonic() - started
        t.update(
            skipped_ms=t.get("skipped_ms", 0) + round(elapsed * 1000),
            skipped_count=t.get("skipped_count", 0) + 1,
            seconds=round(t["seconds"] + THINK_SECONDS, 2),
            wall=round(t.get("wall", t["seconds"]) + elapsed, 2),
            stale=0,
            message=f"已跳过（{reason}），正在选择其他玩法",
        )
        finish = self.finish_reason(t, action.kind, len(t["events"]))
        if finish:
            t.update(phase="analysis", finish=finish, message="正在生成个人报告")
        elif (
            t["minutes"] is None
            and t["max_steps"] is None
            and t["skipped"]["count"] >= 3
        ):
            t.update(
                state="paused",
                cause="consecutive_skips",
                message="连续 3 次决策被拦截，已暂停。请检查现场后再恢复。",
            )
        self.db.save(t)

    @staticmethod
    async def only_typed(t, tab, folder):
        """A name typed but never submitted made no save. Reloading only cleared the box."""
        inputs = [e for e in t["events"] if e.get("input_sent")]
        typed = None
        # Typing it again after an earlier reload is still only typing.
        while inputs and inputs[-1]["kind"] == "nickname":
            typed = inputs.pop()
        if not typed or any(e["kind"] == "nickname" for e in inputs):
            return False
        before = folder / typed["before"]
        return (
            before.is_file()
            and change(before.read_bytes(), await tab.frame()) < 0.05
        )

    async def play(self, t, tab, folder):
        gaze = (
            Gaze(t["vision_seed"], t["player"]["reading"], t["vision_policy"])
            if limited(t)
            else None
        )
        input_png = None
        scene_start = len(t["events"]) + 1
        hiccup = False
        # A resumed browser must be able to restore a compatible state.
        if t["events"]:
            old = folder / t["events"][-1]["after"]
            if await tab.same_player():
                t.update(verified_at=time.time(), check_alias=True)
            elif t.get("check_alias") or (
                any(e["kind"] == "nickname" for e in t["events"])
                and not await self.only_typed(t, tab, folder)
            ):
                raise Unavailable("device", "原存档身份尚未确认，已停止输入")
            elif any(e["kind"] == "nickname" for e in t["events"]):
                pass  # checked just above: still the opening page, nothing to restore
            elif not old.exists() or change(old.read_bytes(), await tab.frame()) > 0.18:
                raise Unavailable(
                    "device", "重新加载后的现场与存档差异较大，请复核进度"
                )
            if t.get("previous_end") and not t.get("reopened_at"):
                t["reopened_at"] = time.time()
                t["interval_ms"] = max(
                    0, round((t["reopened_at"] - t["previous_end"]) * 1000)
                )
        while not t["finish"]:
            self.require(t)
            exhausted = self.finish_reason(t, None, len(t["events"]))
            if exhausted:
                t.update(phase="analysis", finish=exhausted, message="正在生成个人报告")
                self.db.save(t)
                break
            seq = len(t["events"]) + 1
            started = time.monotonic()
            first = await tab.frame()
            if personal_feedback(t):
                before_record = frame_record(tab, first)
            key = uid()
            before = folder / (
                f"{seq:04d}-before-{key}.png" if gaze else f"{seq:04d}-before.png"
            )
            before.write_bytes(first)
            decision_image = before
            view = None
            if gaze:
                if t.get("decision_view"):
                    t.setdefault("unused_views", []).append(t.pop("decision_view"))
                try:
                    view = gaze.observe(
                        first,
                        getattr(tab, "redactions", ()),
                        getattr(tab, "scene", None),
                    )
                    decision_image = folder / f"{seq:04d}-view-{key}.png"
                    decision_image.write_bytes(view.png)
                except (OSError, ValueError, TypeError) as exc:
                    raise Unavailable(
                        "vision", "生成个人视图失败，未发送完整画面"
                    ) from exc
                if not view.continuous:
                    scene_start = seq
                t["decision_view"] = dict(
                    file=decision_image.name,
                    before=before.name,
                    id=key,
                    attempt=t["attempt"],
                    digest=sha256(view.png).hexdigest(),
                    size=view.size,
                    regions=view.regions,
                    scene_start=scene_start,
                    can_look=t["allow_look"] and view.looks < MAX_LOOKS,
                )
            t.update(preview=before.name, observed=time.time())
            if not t.get("skipped") and not hiccup:
                t["message"] = "正在观察画面"
            self.db.save(t)
            self.live[t["id"]] = (first, time.time())
            stream = asyncio.create_task(self.live_view(tab, t["id"]))
            deciding = time.monotonic()
            try:
                a = await self.model.decide(t, decision_image)
                hiccup = False
            except Unavailable as exc:
                # One passing failure of the model shouldn't reload the game: that drops
                # whatever was open or half typed. Look again and ask once more.
                if exc.cause != "retry" or hiccup:
                    raise
                hiccup = True
                t["message"] = "模型暂时没有回应，正在重新观察"
                continue
            finally:
                stream.cancel()
                with suppress(asyncio.CancelledError):
                    await stream
            decided = time.monotonic()
            self.require(t)
            requested = a.kind
            forced_reason = None
            if t.get("prior_steps") and a.kind in ("abandon", "stop", "complete"):
                a.kind = "wait"
                a.exit_intent = True
                a.label = "记录退出意愿，继续观察"
                forced_reason = "resume_until_time"
            elif t["mode"] == "target" and a.kind in ("abandon", "stop"):
                a.exit_intent = True
                if not can_end_early(t):
                    a.kind = "wait"
                    forced_reason = "target_limit"
                    a.label = "记录退出意愿，继续观察"
            elif t["mode"] == "natural" and a.kind == "complete":
                a.kind = "stop"
            if not await tab.fresh(first, a) or time.monotonic() - started > 95:
                t["stale_ms"] = t.get("stale_ms", 0) + round(
                    (time.monotonic() - started) * 1000
                )
                t["stale_count"] = t.get("stale_count", 0) + 1
                t.update(stale=t["stale"] + 1, message="画面已改变，丢弃旧动作")
                self.db.save(t)
                if t["stale"] >= 4:
                    raise Unavailable("device", "连续四次画面变化，旧操作均未发送")
                continue
            try:
                if a.kind == "nickname" and (t.get("parent") or t.get("verified_at")):
                    raise Unavailable("policy", "沿用原存档，不能新建角色")
                if a.kind == "look" and not (view and t["decision_view"]["can_look"]):
                    raise Unavailable("policy", "当前不可再看")
                if (
                    view
                    and a.kind in ("nickname", "drag")
                    and (
                        not view.contains(a.x, a.y)
                        or (a.kind == "drag" and not view.contains(a.end_x, a.end_y))
                    )
                ):
                    raise Unavailable("policy", "精细操作落点在清晰区外")
                await tab.check(a)
            except Unavailable as exc:
                # Only a rejected input is safe to skip. Session and policy failures
                # outside this preflight still suspend the task.
                if exc.cause != "policy":
                    raise
                self.skip_action(t, a, str(exc), started)
                if t["state"] == "paused":
                    return
                continue
            self.require(t)
            elapsed = time.monotonic() - started
            looking = a.kind == "look"
            pace = habits.seconds(t, a)
            cost = LOOK_SECONDS if looking else pace or THINK_SECONDS
            # Once a person's thinking would use up the session, send no further input.
            # A request to stop is a non-input and can still be recorded as such.
            if (
                t["minutes"] is not None
                and (
                    round(t["seconds"] + cost, 2) > t["minutes"] * 60
                    or (not looking and t["seconds"] + cost >= t["minutes"] * 60)
                )
                and requested not in ("stop", "abandon", "complete")
            ):
                t.update(
                    seconds=round(t["seconds"] + cost, 2),
                    wall=round(t.get("wall", t["seconds"]) + elapsed, 2),
                    cutoff_ms=round(elapsed * 1000),
                    phase="analysis",
                    finish="达到计划时长",
                    message="正在生成个人报告",
                )
                self.db.save(t)
                break
            t.update(
                pending={
                    "id": key,
                    "label": a.label,
                    "time": time.time(),
                    "observation_only": looking,
                },
                message=a.label,
            )
            self.db.save(t)
            executing = time.monotonic()
            settle = 0 if looking else await tab.send(a)
            sent = executing if looking else time.monotonic()
            last = await tab.frame()
            # The model's own thinking time isn't play: a person's is counted instead.
            # A measured pace already spans the whole gap between two inputs.
            played = (
                cost
                if looking or pace
                else round(cost + time.monotonic() - executing, 2)
            )
            after = folder / f"{seq:04d}-after.png"
            after.write_bytes(last)
            await tab.checkpoint()
            ended = time.monotonic()
            t["wall"] = round(t.get("wall", t["seconds"]) + ended - started, 2)
            t["seconds"] = round(t["seconds"] + played, 2)
            changed = change(first, last) > 0.003
            event = dict(
                **a.model_dump(include=set(Action.model_fields)),
                requested_kind=requested,
                forced_continue=bool(forced_reason),
                forced_reason=forced_reason,
                segment_start=seq == t.get("prior_steps", 0) + 1,
                input_sent=a.kind in ("click", "drag", "nickname", "scroll"),
                model=t.get("call_model"),
                timing_ms=dict(
                    capture=round((deciding - started) * 1000),
                    inference=round((decided - deciding) * 1000),
                    preflight=round((executing - decided) * 1000),
                    execution=round((sent - executing) * 1000),
                    settle=settle,
                    readback=round((ended - sent) * 1000),
                    simulated=None,
                ),
                seq=seq,
                decision=seq - t.get("prior_steps", 0) + t.get("skipped_count", 0),
                id=key,
                device=t["device"],
                project=t["project"],
                player=t["player"]["id"],
                revision=t["build"]["revision"],
                time=time.time(),
                before=before.name,
                after=after.name,
                changed=changed,
                target=getattr(tab, "target", None),
                outcome="observed",
                elapsed=t["seconds"],
                played=played,
                attempt=t["attempt"],
            )
            if a.exit_intent or a.kind == "abandon":
                t["first_intent"] = t["first_intent"] or seq
            if view:
                event["vision"] = t.pop("decision_view")
                if a.kind == "click":
                    event["outside_clear"] = not view.contains(a.x, a.y)
            if personal_feedback(t):
                event["frame_record"] = {
                    "before": before_record,
                    "after": frame_record(tab, last),
                }
                apply_observation(t, a, event)
            else:
                apply_observation(
                    t,
                    a,
                    event,
                    prior_png=input_png,
                    current_png=view.png if view else None,
                )
            t.pop("skipped", None)
            t["events"].append(event)
            t.update(pending=None, preview=after.name, observed=time.time(), stale=0)
            finish = self.finish_reason(t, a.kind, seq)
            if finish:
                t.update(phase="analysis", finish=finish, message="正在生成个人报告")
            self.db.receipt(t, key)
            if gaze:
                if event["input_sent"] and not personal_feedback(t):
                    # Only older, calibrated plans keep a personal-image baseline.
                    input_png = view.png
                gaze.commit(view, event)
            self.require(t)
