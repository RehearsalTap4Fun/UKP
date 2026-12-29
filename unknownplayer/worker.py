"""Local PC execution adapter. Only commands associated with a current lease can reach the game."""

import asyncio
import logging
import time
from contextlib import suppress

from playwright.async_api import Error as BrowserError

from .analysis import validate_report
from .gateway import Unavailable
from .patience import THINK_SECONDS
from .schema import can_end_early, uid
from .store import FINAL, Conflict
from .web import Browser, change

log = logging.getLogger(__name__)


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
        if t["pending"]:
            raise Unavailable(
                "ambiguous", "上次输入的回执缺失，为避免重放，需终止并另建任务"
            )
        if t["phase"] == "play":
            async with self.adapter(self.db, t) as tab:
                await self.play(t, tab, folder)
        self.require(t)
        files = [
            folder / e["after"] for e in t["events"] if (folder / e["after"]).is_file()
        ]
        selected = files[:1] + files[max(1, len(files) - 4) :]
        if t.get("prior_steps"):
            new = [p for p in files if int(p.name.split("-")[0]) > t["prior_steps"]]
            if new:
                selected = [
                    new[i]
                    for i in sorted({round((len(new) - 1) * j / 7) for j in range(8)})
                ]
        report = await self.model.analyze(t, self.db.find("plan", t["plan"]), selected)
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
        if t["max_steps"] is not None and seq >= t["max_steps"]:
            return "达到步数上限"
        if t["minutes"] is not None and t["seconds"] >= t["minutes"] * 60:
            return "达到计划时长"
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
        t.update(
            seconds=round(t["seconds"] + THINK_SECONDS, 2),
            wall=round(t.get("wall", t["seconds"]) + time.monotonic() - started, 2),
            stale=0,
            message=f"已跳过（{reason}），正在选择其他玩法",
        )
        finish = self.finish_reason(t, action.kind, len(t["events"]))
        if finish:
            t.update(phase="analysis", finish=finish, message="正在生成个人报告")
        self.db.save(t)

    async def play(self, t, tab, folder):
        # A resumed browser must be able to restore a compatible state.
        if t["events"]:
            old = folder / t["events"][-1]["after"]
            if await tab.same_player():
                t.update(verified_at=time.time(), check_alias=True)
            elif t.get("check_alias") or any(
                e["kind"] == "nickname" for e in t["events"]
            ):
                raise Unavailable("device", "原存档身份尚未确认，已停止输入")
            elif not old.exists() or change(old.read_bytes(), await tab.frame()) > 0.18:
                raise Unavailable(
                    "device", "重新加载后的现场与存档差异较大，请复核进度"
                )
        while not t["finish"]:
            self.require(t)
            seq = len(t["events"]) + 1
            started = time.monotonic()
            first = await tab.frame()
            before = folder / f"{seq:04d}-before.png"
            before.write_bytes(first)
            t.update(preview=before.name, observed=time.time())
            if not t.get("skipped"):
                t["message"] = "正在观察画面"
            self.db.save(t)
            self.live[t["id"]] = (first, time.time())
            stream = asyncio.create_task(self.live_view(tab, t["id"]))
            try:
                a = await self.model.decide(t, before)
            finally:
                stream.cancel()
                with suppress(asyncio.CancelledError):
                    await stream
            self.require(t)
            if t.get("prior_steps") and a.kind in ("abandon", "stop", "complete"):
                a.kind = "wait"
                a.exit_intent = True
                a.label = "记录退出意愿，继续观察"
            elif t["mode"] == "target" and a.kind in ("abandon", "stop"):
                a.exit_intent = True
                if not can_end_early(t):
                    a.kind = "wait"
            elif t["mode"] == "natural" and a.kind == "complete":
                a.kind = "stop"
            if not await tab.fresh(first, a) or time.monotonic() - started > 95:
                t.update(stale=t["stale"] + 1, message="画面已改变，丢弃旧动作")
                self.db.save(t)
                if t["stale"] >= 4:
                    raise Unavailable("device", "连续四次画面变化，旧操作均未发送")
                continue
            try:
                if a.kind == "nickname" and (t.get("parent") or t.get("verified_at")):
                    raise Unavailable("policy", "沿用原存档，不能新建角色")
                await tab.check(a)
            except Unavailable as exc:
                # Only a rejected input is safe to skip. Session and policy failures
                # outside this preflight still suspend the task.
                if exc.cause != "policy":
                    raise
                self.skip_action(t, a, str(exc), started)
                continue
            self.require(t)
            t.pop("skipped", None)
            key = uid()
            t.update(
                pending={"id": key, "label": a.label, "time": time.time()},
                message=a.label,
            )
            self.db.save(t)
            sent = time.monotonic()
            await tab.send(a)
            last = await tab.frame()
            # The model's own thinking time isn't play: a person's is counted instead.
            played = round(THINK_SECONDS + time.monotonic() - sent, 2)
            after = folder / f"{seq:04d}-after.png"
            after.write_bytes(last)
            await tab.checkpoint()
            t["wall"] = round(
                t.get("wall", t["seconds"]) + time.monotonic() - started, 2
            )
            t["seconds"] = round(t["seconds"] + played, 2)
            changed = change(first, last) > 0.003
            event = dict(
                **a.model_dump(),
                seq=seq,
                id=key,
                device=t["device"],
                project=t["project"],
                player=t["player"]["id"],
                revision=t["build"]["revision"],
                time=time.time(),
                before=before.name,
                after=after.name,
                changed=changed,
                outcome="observed",
                elapsed=t["seconds"],
                played=played,
                attempt=t["attempt"],
            )
            if a.exit_intent or a.kind == "abandon":
                t["first_intent"] = t["first_intent"] or seq
            if a.memory:
                t["memory"].append(
                    {"event": seq, "text": a.memory, "emotion": a.emotion}
                )
            t["events"].append(event)
            t.update(pending=None, preview=after.name, observed=time.time(), stale=0)
            finish = self.finish_reason(t, a.kind, seq)
            if finish:
                t.update(phase="analysis", finish=finish, message="正在生成个人报告")
            self.db.receipt(t, key)
            self.require(t)
