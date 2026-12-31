"""Play tasks from a shared workbench on this computer.

Everything runs against a local store, so a lost connection never stops a run.
Progress is copied to the workbench whenever it can be reached.
"""

import argparse
import asyncio
import json
import logging
import os
import socket
from contextlib import suppress
from hashlib import sha256
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit

from .gateway import Subscription, Unavailable
from .hub import PROTOCOL
from .launcher import try_lock
from .schema import ExecutionSettings
from .store import FINAL, Conflict, Store, dump
from .vision import VERSIONS, available, compatible, view_files, views
from .worker import Worker

log = logging.getLogger(__name__)
SYNC_SECONDS = 1.5
RETRY_SECONDS = 15


class Refused(Exception):
    """The workbench answered, but said no."""

    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status


class Link:
    def __init__(self, center, token="", base="/v1/device/"):
        parts = urlsplit(center)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("工作台地址应类似 http://192.0.2.10:18738")
        self.parts, self.token, self.base = parts, token, base

    def call(self, method, path, data):
        # Connect directly, with no system proxy or redirects to leak the token to.
        kind = HTTPSConnection if self.parts.scheme == "https" else HTTPConnection
        conn = kind(self.parts.hostname, self.parts.port, timeout=20)
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode("utf8")
        try:
            headers = {"X-Workbench": "local"}
            if self.token:
                headers["Authorization"] = "Bearer " + self.token
            conn.request(method, self.base + path, data, headers)
            response = conn.getresponse()
            answer = json.loads(response.read())
        except (HTTPException, ValueError) as exc:
            raise OSError("工作台回复无效") from exc
        finally:
            conn.close()
        if response.status >= 500:
            raise OSError("工作台暂时不可用")
        if response.status != 200:
            raise Refused(response.status, str(answer.get("detail", "")))
        return answer


class Runner:
    def __init__(self, db, link, games=None, worker=None):
        self.db, self.link = db, link
        # Project id to this device's own {"url", "version"}.
        self.games = games or {}
        self.model = Subscription(db)
        self.worker = worker or Worker(db, self.model)
        self.connected = None

    def note(self, key):
        """What the workbench already has of one task. Kept across restarts."""
        return self.db.find("sync", key) or dict(
            id=key, digest="", ack="", frames={}, closed=False
        )

    def keep(self, note):
        with self.db.tx():
            self.db.put("sync", note)

    def localized(self, project):
        game = self.games.get(project["id"])
        return {**project, "url": game["url"]} if game else project

    def capabilities(self):
        capabilities = set(self.worker.adapter.capabilities)
        if not self.db.settings()["limited_vision_enabled"]:
            capabilities -= set(VERSIONS)
        return sorted(capabilities)

    def adopt(self, task, plan):
        if self.db.find("task", task["id"]):
            return
        if (
            not compatible(task, self.capabilities())
            or task.get("feedback_source") != plan.get("feedback_source")
            or task.get("habits") != plan.get("habits")
            or task.get("vision_policy", "full") != plan.get("vision_policy", "full")
            or task.get("allow_look", False) != plan.get("allow_look", False)
        ):
            log.warning("设备不支持任务所需能力或视野设置不一致，未接收任务")
            return
        build = self.localized(task["build"])
        provider = self.db.settings()["provider"]
        task = {k: v for k, v in task.items() if k not in ("runner", "command")}
        task.update(
            build=build,
            target="local",
            lease=None,
            message="",
            provider=provider,
            model="Claude" if provider == "claude" else "Codex · ChatGPT",
        )
        with self.db.tx():
            self.db.put("plan", plan)
            self.db.put("task", task)

    def request(self):
        tasks = {t["id"]: t for t in self.db.tasks()}
        open_ = [k for k in tasks if not self.note(k)["closed"]]
        busy = [
            t
            for t in tasks.values()
            if t["state"] in ("queued", "running", "waiting", "pausing", "cancelling")
        ]
        settings = self.db.settings()
        return dict(
            protocol=PROTOCOL,
            # Don't take work that would only stop at the sign-in check.
            free=0
            if self.model.status == "登录待检查"
            else max(0, settings["max_parallel"] - len(busy)),
            known=open_,
            games={k: v["version"] for k, v in self.games.items()},
            status=dict(
                provider=settings["provider"],
                capabilities=self.capabilities(),
                subscription=self.model.status,
                budget_usd=settings["budget_usd"],
                spent_usd=self.db.spent(),
                max_parallel=settings["max_parallel"],
                running=len(self.worker.running),
            ),
        )

    def apply(self, answer):
        for project in answer["projects"]:
            self.db.adopt_project(self.localized(project))
        plans = {p["id"]: p for p in answer["plans"]}
        for task in answer["tasks"]:
            self.adopt(task, plans[task["plan"]])
        for command in answer["commands"]:
            note = self.note(command["task"])
            if note["ack"] == command["id"]:
                continue
            # Too late or repeated is fine. The next report shows the actual state.
            with suppress(Conflict):
                self.db.control(command["task"], command["verb"])
            note["ack"] = command["id"]
            self.keep(note)
        for key in answer["gone"]:
            self.close(key)

    def close(self, key):
        with suppress(Conflict):
            self.db.control(key, "cancel")
        self.keep({**self.note(key), "closed": True})

    async def push(self, task):
        note = self.note(task["id"])
        if note["closed"]:
            return
        shown = {
            k: v for k, v in task.items() if k not in ("lease", "alias", "vision_seed")
        }
        folder = self.db.root / "frames" / task["id"]
        personal = view_files(task)
        missing = {
            v["file"] for v in views(task) if not available(folder, {"vision": v})
        }
        if personal:
            missing.update(name for name in personal if not (folder / name).is_file())
            shown["missing_views"] = sorted(missing)
        mark = sha256(dump([shown, note["ack"]]).encode("utf8")).hexdigest()
        if mark == note["digest"]:
            return
        path = "tasks/" + task["id"]
        names = {e[k] for e in task["events"] for k in ("before", "after")}
        names.update(personal)
        # A frame is overwritten when a decision is repeated, so names aren't enough.
        for name in sorted(names | {task["preview"]} - {None}):
            file = folder / name
            if name in missing or not file.is_file() or file.is_symlink():
                continue
            stat = file.stat()
            version = f"{stat.st_size}:{stat.st_mtime_ns}"
            if note["frames"].get(name) == version:
                continue
            await asyncio.to_thread(
                self.link.call, "PUT", f"{path}/frames/{name}", file.read_bytes()
            )
            note["frames"][name] = version
        ack = note["ack"]
        reply = await asyncio.to_thread(
            self.link.call, "PUT", path, dict(task=shown, ack=ack)
        )
        note.update(digest=mark)
        self.keep(note)
        if reply["state"] in FINAL:
            # It may have been cancelled there while this device was away.
            self.close(task["id"])

    async def sync(self):
        """One round. Progress goes first, so a finished task frees its place."""
        for task in self.db.tasks():
            try:
                await self.push(task)
            except Refused as exc:
                if exc.status == 410:
                    self.close(task["id"])
                elif exc.status == 401:
                    raise
                else:
                    log.warning("工作台未接受进度：%s", exc)
        self.apply(
            await asyncio.to_thread(self.link.call, "POST", "sync", self.request())
        )

    async def keep_synced(self):
        wait = SYNC_SECONDS
        while True:
            try:
                await self.sync()
                if not self.connected:
                    print("已连接工作台，等待任务。")
                wait, self.connected = SYNC_SECONDS, True
            except OSError:
                if self.connected is not False:
                    print("连不上工作台，已开始的任务会继续，恢复后补传。")
                wait, self.connected = min(RETRY_SECONDS, wait * 2), False
            await asyncio.sleep(wait)

    async def keep_signed_in(self):
        while True:
            if self.model.status != "订阅已连接":
                with suppress(Unavailable):
                    await self.model.check()
            await asyncio.sleep(60)

    async def run(self):
        self.db.recover()
        with suppress(Unavailable):
            await self.model.check()
        if self.model.status != "订阅已连接":
            print("模型订阅未登录，登录前不会领取任务。")
        jobs = [
            asyncio.create_task(self.worker.run()),
            asyncio.create_task(self.keep_signed_in()),
        ]
        try:
            await self.keep_synced()
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)


def save_private(path, data):
    temp = path.with_suffix(".new")
    temp.unlink(missing_ok=True)
    with os.fdopen(
        os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
    ) as f:
        json.dump(data, f)
    temp.replace(path)


def read_config(root):
    path = root / "runner.json"
    return json.loads(path.read_text(encoding="utf8")) if path.is_file() else {}


def pair(center, code, name):
    answer = Link(center).call(
        "POST", "pair", dict(protocol=PROTOCOL, code=code, name=name)
    )
    return dict(center=center, id=answer["id"], token=answer["token"])


class Membership:
    """This workbench's own seat in a shared one, joined and left from its page."""

    def __init__(self, root, make=Runner):
        self.root = Path(root) / "runner"
        self.make = make
        self.runner = self.job = self.lock = None
        self.error = ""

    @property
    def busy(self):
        return bool(self.runner and self.runner.worker.running)

    def status(self):
        saved = read_config(self.root)
        if not saved.get("token"):
            return dict(joined=False, error=self.error)
        row = dict(joined=True, center=saved["center"], error=self.error)
        if self.runner:
            row.update(self.runner.request()["status"], connected=self.runner.connected)
        return row

    def start(self):
        saved = read_config(self.root)
        if self.job or not saved.get("token"):
            return
        self.lock = (self.root / "server.lock").open("a+b")
        if not try_lock(self.lock):
            self.lock.close()
            self.lock = None
            self.error = "本机另有执行端窗口在运行，请先关闭它"
            return
        self.error = ""
        self.runner = self.make(
            Store(self.root),
            Link(saved["center"], saved["token"]),
            saved.get("games", {}),
        )
        self.job = asyncio.create_task(self.play(self.runner))

    async def play(self, runner):
        try:
            await runner.run()
        except Refused as exc:
            self.error = str(exc)
        except Exception:
            log.exception("执行端停止")
            self.error = "执行端异常停止，请重启工作台"
        finally:
            runner.connected = False

    async def stop(self):
        if self.job:
            self.job.cancel()
            await asyncio.gather(self.job, return_exceptions=True)
            self.runner.db.db.close()
            self.lock.close()
        self.runner = self.job = self.lock = None

    async def join(self, center, code, name, settings):
        if read_config(self.root).get("token"):
            raise Conflict("本机已加入一个工作台，请先退出")
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            saved = await asyncio.to_thread(pair, center, code, name)
        except Refused as exc:
            raise Conflict(str(exc))
        except ValueError as exc:
            raise Conflict(str(exc))
        except OSError:
            raise Conflict("连不上这个工作台，请确认两台电脑在同一网络")
        db = Store(self.root)
        db.set_settings(settings)
        db.db.close()
        save_private(self.root / "runner.json", saved)
        self.start()

    async def leave(self):
        saved = read_config(self.root)
        if not saved:
            return
        await self.stop()
        # Its unfinished tasks belong to that workbench, never to the next one.
        db = Store(self.root)
        db.recover()
        for t in db.tasks():
            with suppress(Conflict):
                db.control(t["id"], "cancel")
        db.db.close()
        (self.root / "runner.json").unlink(missing_ok=True)
        self.error = ""
        # Away or already removed there: leaving still works on this side.
        with suppress(Refused, OSError):
            link = Link(saved["center"], saved["token"])
            await asyncio.to_thread(link.call, "POST", "leave", {})


def options():
    p = argparse.ArgumentParser(
        prog="python -m unknownplayer.runner", description="在本机执行公共工作台的任务"
    )
    p.add_argument("--center", help="工作台地址，如 http://192.0.2.10:18738")
    p.add_argument("--pair", metavar="配对码", help="首次接入时填写")
    p.add_argument("--name", default=socket.gethostname()[:48], help="设备名称")
    p.add_argument("--provider", choices=("codex", "claude"), help="本机的模型来源")
    p.add_argument("--budget", type=float, help="Claude 花费上限，美元")
    p.add_argument("--parallel", type=int, help="同时体验的玩家数")
    p.add_argument(
        "--game",
        nargs=3,
        action="append",
        metavar=("项目编号", "地址", "版本"),
        help="本机访问同一游戏所用的地址和版本",
    )
    return p.parse_args()


def configure(root, args):
    saved = read_config(root)
    if args.pair:
        if not args.center:
            raise SystemExit("配对时请用 --center 填写工作台地址")
        try:
            saved.update(pair(args.center, args.pair, args.name))
        except (Refused, OSError, ValueError) as exc:
            raise SystemExit(f"配对未成功：{exc}")
    elif args.center and saved:
        saved["center"] = args.center
    if not saved.get("token"):
        raise SystemExit("请先在工作台生成配对码，再用 --center 和 --pair 接入")
    for key, url, version in args.game or []:
        if urlsplit(url).scheme not in ("http", "https"):
            raise SystemExit("游戏地址应以 http:// 或 https:// 开头")
        saved.setdefault("games", {})[key] = dict(url=url, version=version)
    save_private(root / "runner.json", saved)
    return saved


def main():
    args = options()
    home = os.environ.get("UP_HOME") or (
        Path(os.environ.get("LOCALAPPDATA", Path.home())) / "UnknownPlayer"
    )
    # Apart from the local workbench's data, so both can run on one computer.
    root = (Path(home) / "runner").resolve()
    root.mkdir(parents=True, exist_ok=True)
    with (root / "server.lock").open("a+b") as lock:
        if not try_lock(lock):
            raise SystemExit("本机的执行端已在运行，可能是工作台已加入")
        saved = configure(root, args)
        db = Store(root)
        changes = dict(
            provider=args.provider,
            budget_usd=args.budget,
            max_parallel=args.parallel,
        )
        changes = {k: v for k, v in changes.items() if v is not None}
        if not db.find("settings", "local"):
            changes.setdefault("max_parallel", 1)
        if changes:
            try:
                db.set_settings(ExecutionSettings(**changes))
            except ValueError:
                raise SystemExit("额度上限应大于 0，同时体验人数应为 1 到 24")
        runner = Runner(
            db, Link(saved["center"], saved["token"]), saved.get("games", {})
        )
        try:
            asyncio.run(runner.run())
        except Refused as exc:
            raise SystemExit(f"已停止：{exc}")
        except ValueError as exc:
            raise SystemExit(str(exc))
        finally:
            db.db.close()


if __name__ == "__main__":
    with suppress(KeyboardInterrupt):
        main()
