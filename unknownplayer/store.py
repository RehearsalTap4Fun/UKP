"""Single-writer SQLite repository. A task is an immutable plan snapshot plus its journal."""

import json
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

from .habits import CAPABILITY as HABITS
from .schema import TEMPLATES, ExecutionSettings, Project, uid
from .vision import PERSONAL_FEEDBACK, available, compatible, limited


class Conflict(Exception):
    pass


FINAL = {"done", "cancelled", "failed"}


def elsewhere(task):
    """Played by a paired device, or reserved for one. Never by this computer."""
    return bool(
        task.get("runner") or task.get("target", "local") not in ("local", "any")
    )


def prevents_restart(task):
    return not elsewhere(task) and bool(
        task.get("lease")
        or task.get("pending")
        or task.get("state") not in FINAL | {"paused", "blocked"}
    )


PILOT_FILE = Path(__file__).resolve().parents[1] / "pilot.local.json"


def initial_project():
    data = (
        json.loads(PILOT_FILE.read_text(encoding="utf-8-sig"))
        if PILOT_FILE.is_file()
        else dict(name="我的游戏", url="https://example.invalid/", version="Web 试点")
    )
    return Project(**data, id="pilot", revision=1)


def dump(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def allowed(project):
    return project["policy"] != "private" and project["safe"]


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self.db = sqlite3.connect(
            self.root / "studio.sqlite", check_same_thread=False, timeout=10
        )
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS objects(kind TEXT,id TEXT,body TEXT,PRIMARY KEY(kind,id))"
        )
        with self.tx():
            if not self.all("project"):
                self.put("project", initial_project().model_dump())
                for item in TEMPLATES:
                    self.put("player", item)

    @contextmanager
    def tx(self):
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    def put(self, kind, row):
        self.db.execute(
            "INSERT INTO objects VALUES(?,?,?) ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body",
            (kind, row["id"], dump(row)),
        )

    def all(self, kind):
        with self.lock:
            return [
                json.loads(r[0])
                for r in self.db.execute(
                    "SELECT body FROM objects WHERE kind=? ORDER BY rowid", (kind,)
                )
            ]

    def find(self, kind, key):
        with self.lock:
            row = self.db.execute(
                "SELECT body FROM objects WHERE kind=? AND id=?", (kind, key)
            ).fetchone()
            return json.loads(row[0]) if row else None

    def projects(self):
        return self.all("project")

    def settings(self):
        saved = self.find("settings", "local") or {}
        return {
            "id": "local",
            **ExecutionSettings(max_parallel=5).model_dump(),
            "budget_since": 0,
            **saved,
        }

    def set_settings(self, item):
        with self.tx():
            row = self.settings()
            changes = item.model_dump(exclude_unset=True)
            if "budget_usd" in changes:
                # Saving a limit starts a new count.
                row["budget_since"] = time.time()
            row.update(changes)
            self.put("settings", row)
        return row

    def parallel_limit(self):
        return self.settings()["max_parallel"]

    def set_parallel_limit(self, limit):
        return self.set_settings(ExecutionSettings(max_parallel=limit))

    def spend(self, usd):
        with self.tx():
            self.put("spend", {"id": uid(), "time": time.time(), "usd": usd})

    def spent(self):
        since = self.settings()["budget_since"]
        return round(sum(r["usd"] for r in self.all("spend") if r["time"] >= since), 4)

    def tasks(self, plan=None):
        return [t for t in self.all("task") if not plan or t["plan"] == plan]

    def get(self, key):
        task = self.find("task", key)
        if not task:
            raise Conflict("没有此任务")
        return task

    def recent_audit(self, project):
        with self.lock:
            rows = self.db.execute(
                "SELECT body FROM objects WHERE kind=? ORDER BY rowid DESC LIMIT 6",
                ("audit:" + project,),
            )
            return [json.loads(row[0]) for row in rows]

    @contextmanager
    def outbound(self, project, kind, task, frames, provider="codex"):
        # This check runs after queueing and authentication, immediately before launch.
        key = "audit:" + project["id"]
        with self.tx():
            current = self.find("project", project["id"])
            permit = bool(
                current
                and allowed(current)
                and current["revision"] == project["revision"]
                and (
                    task is None
                    or (self.valid(task) and task["project"] == project["id"])
                )
            )
            if permit and task and kind == "decision":
                stored = self.get(task["id"])
                permit = task.get("vision_policy", "full") == stored.get(
                    "vision_policy", "full"
                )
                if limited(stored):
                    permit = bool(
                        permit
                        and task.get("feedback_source") == stored.get("feedback_source")
                        and frames == 1
                        and task.get("decision_view")
                        and dump(task["decision_view"])
                        == dump(stored.get("decision_view"))
                    )
            row = dict(
                id=uid(),
                time=time.time(),
                revision=project["revision"],
                vision_policy=task.get("vision_policy", "full") if task else None,
                kind=kind,
                frames=frames,
                provider=provider,
                task=task["id"] if task else None,
                player_policy=task.get("player_policy", "classic") if task else None,
                result="started" if permit else "denied",
            )
            self.put(key, row)
        if not permit:
            raise Conflict("任务或项目权限已变更，未向模型发送数据")
        try:
            yield row
            row["result"] = "ok"
        except BaseException as exc:
            row["result"] = getattr(exc, "cause", "interrupted")
            raise
        finally:
            with self.tx():
                self.put(key, row)

    def set_player(self, item):
        with self.tx():
            old = self.find("player", item.id)
            if not self.find("project", item.project) or (
                old and old.get("project", "pilot") != item.project
            ):
                raise Conflict("玩家档案不属于当前项目")
            if old and item.version != old["version"]:
                raise Conflict("档案已更新，请刷新")
            new = item.model_dump()
            new["version"] = old["version"] + 1 if old else 1
            self.put("player", new)
            return new

    def set_project(self, item):
        with self.tx():
            old = self.find("project", item.id)
            if old and old["revision"] != item.revision:
                raise Conflict("项目已更新，请刷新")
            new = item.model_dump()
            new["revision"] = (old or {}).get("revision", 0) + 1
            self.put("project", new)
            if not old:
                for preset in TEMPLATES:
                    self.put("player", {**preset, "id": uid(), "project": item.id})
            for t in self.tasks():
                if t["project"] == item.id and t["state"] not in FINAL:
                    t.update(
                        state="blocked",
                        message="项目策略或游戏版本已变更，请核对后恢复",
                        cause="policy",
                        lease=None,
                    )
                    self.put("task", t)
            return new

    def adopt_project(self, project):
        """On a device: follow the workbench, and stop runs published before a change."""
        with self.tx():
            old = self.find("project", project["id"])
            if old == project:
                return
            self.put("project", project)
            for t in self.tasks():
                if (
                    t["project"] == project["id"]
                    and t["state"] not in FINAL
                    and t["build"] != project
                ):
                    t.update(
                        state="blocked",
                        message="项目策略或游戏版本已变更，请核对后恢复",
                        cause="policy",
                        lease=None,
                    )
                    self.put("task", t)

    def continuation(self, source, project, players):
        plan = self.find("plan", source)
        if (
            not plan
            or plan["project"] != project["id"]
            or plan["build"] != project
            or plan["mode"] != "natural"
        ):
            raise Conflict("原计划的项目、版本、策略或模式不兼容")
        previous = {t["player"]["id"]: t for t in self.tasks(source)}
        linked = {
            t.get("parent")
            for t in self.tasks()
            if t["state"] != "cancelled"
            or len(t["events"]) > t.get("prior_steps", 0)
            or t.get("pending")
        }
        result = {}
        for player in players:
            t = previous.get(player["id"])
            if (
                not t
                or t["player"] != player
                or t["state"] != "done"
                or t["pending"]
                or not t["events"]
                or t["id"] in linked
            ):
                raise Conflict("请使用已完成且未续玩的原始玩家和存档")
            if t.get("runner"):
                raise Conflict("存档在当时执行的设备上，暂不支持在工作台续玩")
            if t["seconds"] >= player["session"] * 60:
                raise Conflict(player["name"] + "已达到档案时长")
            state = self.root / "sessions" / (t["id"] + ".json")
            folder = self.root / "frames" / t["id"]
            if not state.is_file() or any(
                not (folder / e[k]).is_file()
                for e in t["events"]
                for k in ("before", "after")
            ):
                raise Conflict("缺少检查点或回放帧，不能沿用存档")
            if limited(t) and not all(available(folder, e) for e in t["events"]):
                raise Conflict("缺少历史个人视图，不能沿用存档")
            try:
                storage = json.loads(state.read_text(encoding="utf8"))
                if not isinstance(storage, dict) or not (
                    storage.get("origins") or storage.get("cookies")
                ):
                    raise ValueError()
            except (ValueError, OSError):
                raise Conflict("浏览器检查点无效")
            result[player["id"]] = t
        return result

    def inherit(self, old, new):
        # Fork an immutable, task-local checkpoint. The original history stays readable.
        src = self.root / "frames" / old["id"]
        dst = self.root / "frames" / new["id"]
        dst.mkdir()
        for event in old["events"]:
            for k in ("before", "after"):
                shutil.copyfile(src / event[k], dst / event[k])
            if limited(old):
                name = event["vision"]["file"]
                shutil.copyfile(src / name, dst / name)
        sessions = self.root / "sessions"
        old_state = sessions / (old["id"] + ".json")
        shutil.copyfile(old_state, sessions / (new["id"] + ".json"))
        new.update(
            parent=old["id"],
            prior_steps=len(old["events"]),
            prior_seconds=old["seconds"],
            wall=old.get("wall", old["seconds"]),
            recall_stats=old.get("recall_stats", {}),
            previous_end=old["events"][-1].get("time", old["updated"]),
            check_alias=old["alias"] in old_state.read_text(encoding="utf8"),
            **{
                k: old[k]
                for k in (
                    "alias",
                    "memory",
                    "events",
                    "seconds",
                    "preview",
                    "attempt",
                    "first_intent",
                )
            },
        )

    def publish(self, item, key):
        raw = item.model_dump()
        signature = dump({k: v for k, v in raw.items() if k != "id"})
        with self.tx():
            prev = self.find("request", key)
            if prev:
                if prev["signature"] != signature:
                    raise Conflict("相同请求号的内容不同")
                return self.find("plan", prev["ref"])
            if self.find("plan", item.id):
                raise Conflict("计划已发布")
            project = self.find("project", item.project)
            if not project or not allowed(project):
                raise Conflict("外发受限或未确认无真实扣款能力")
            if item.project_revision not in (None, project["revision"]):
                raise Conflict("项目版本发生变化")
            for player in item.players:
                saved = self.find("player", player.id)
                if player.project != item.project or (
                    saved and saved.get("project", "pilot") != item.project
                ):
                    raise Conflict("请使用本项目的玩家档案")
            target = item.device or "local"
            if target not in ("local", "any") and not self.find("device", target):
                raise Conflict("没有此设备，请刷新后重选")
            if item.source and target != "local":
                raise Conflict("沿用存档只能在保存存档的这台电脑上进行")
            previous = (
                self.continuation(item.source, project, raw["players"])
                if item.source
                else {}
            )
            policy = item.player_policy or "feedback-v1"
            if previous:
                inherited = {
                    t.get("player_policy", "classic") for t in previous.values()
                }
                if len(inherited) != 1 or (
                    item.player_policy and policy not in inherited
                ):
                    raise Conflict("原档续玩必须保持原玩家策略")
                policy = inherited.pop()
            raw["player_policy"] = policy
            vision = item.vision_policy or "full"
            look = item.allow_look if item.allow_look is not None else vision != "full"
            if previous:
                modes = {
                    (t.get("vision_policy", "full"), t.get("allow_look", False))
                    for t in previous.values()
                }
                if len(modes) != 1:
                    raise Conflict("续玩玩家的原视野设置不一致")
                vision, look = modes.pop()
                if item.vision_policy not in (None, vision) or item.allow_look not in (
                    None,
                    look,
                ):
                    raise Conflict("原档续玩必须保持原视野和再看设置")
            if vision != "full" and not self.settings()["limited_vision_enabled"]:
                raise Conflict("有限视野实验已关闭，请先启用再发布")
            raw.update(vision_policy=vision, allow_look=look)
            habits = item.habits
            if previous:
                kept = {t.get("habits") for t in previous.values()}
                if len(kept) != 1 or (habits and habits not in kept):
                    raise Conflict("原档续玩必须保持原来的操作节奏")
                habits = kept.pop()
            if habits:
                raw["habits"] = habits
            if limited(raw) and policy == "feedback-v1":
                # A missing marker on a published task means the earlier, calibrated
                # personal-image check. Continuing a save must preserve that contract.
                sources = {t.get("feedback_source") for t in previous.values()}
                if previous and sources not in ({None}, {PERSONAL_FEEDBACK}):
                    raise Conflict("续玩玩家的反馈版本不一致")
                if not previous or sources == {PERSONAL_FEEDBACK}:
                    raw["feedback_source"] = PERSONAL_FEEDBACK
            now = time.time()
            raw.update(created=now, build=project, owner="local", revision=1)
            self.put("plan", raw)
            # The separate marker distinguishes new plans from history without
            # changing the plan snapshot, JSON export or idempotent retries.
            if len(item.players) > 1:
                self.put("grouping", {"id": item.id, "state": "pending"})
            self.put("request", {"id": key, "signature": signature, "ref": item.id})
            provider = self.settings()["provider"]
            for player in raw["players"]:
                task = dict(
                    id=uid(),
                    plan=item.id,
                    player_policy=policy,
                    vision_policy=vision,
                    allow_look=look,
                    project=item.project,
                    build=project,
                    player=player,
                    state="queued",
                    phase="play",
                    message="",
                    cause="",
                    lease=None,
                    slot="local",
                    required=["web"],
                    device=None,
                    target=target,
                    owner="local",
                    attempt=0,
                    events=[],
                    memory=[],
                    created=now,
                    updated=now,
                    seconds=0,
                    preview=None,
                    pending=None,
                    report=None,
                    finish="",
                    mode=item.mode,
                    goal=item.goal if item.mode == "target" else "",
                    max_steps=item.steps,
                    minutes=None
                    if item.unlimited_time
                    else min(item.minutes or player["session"], player["session"]),
                    provider=provider,
                    model="Claude" if provider == "claude" else "Codex · ChatGPT",
                    alias="UP" + uid()[:6],
                    first_intent=None,
                    stale=0,
                )
                if vision != "full":
                    task["required"].append(vision)
                    task["vision_seed"] = uid()
                if raw.get("habits"):
                    task["habits"] = raw["habits"]
                    task["required"].append(HABITS)
                if raw.get("feedback_source"):
                    task["feedback_source"] = raw["feedback_source"]
                    task["required"].append(raw["feedback_source"])
                if item.source:
                    self.inherit(previous[player["id"]], task)
                self.put("task", task)
            return raw

    def wake(self, now=None):
        now = now or time.time()
        with self.tx():
            for t in self.tasks():
                if (
                    t["state"] == "waiting"
                    and not elsewhere(t)
                    and t.get("next", 0) <= now
                    and t["cause"] in ("quota", "retry")
                ):
                    t.update(state="queued", message="重新检测订阅与现场")
                    self.put("task", t)

    def recover(self):
        with self.tx():
            for t in self.tasks():
                # A paired device keeps playing while this workbench restarts.
                if elsewhere(t):
                    continue
                if t["state"] in ("running", "pausing", "cancelling"):
                    cancel = t["state"] == "cancelling"
                    t.update(
                        state="cancelled" if cancel else "paused",
                        lease=None,
                        cause="restart",
                        message="上次执行中断，恢复前将核对现场",
                    )
                    self.put("task", t)

    def claim(self, device, capabilities=("web",), *, slot="local"):
        now = time.time()
        with self.tx():
            tasks = [t for t in self.tasks() if not elsewhere(t)]
            # A local setting spans all projects. Count pausing jobs until release.
            active = [t for t in tasks if t["lease"]]
            if len(active) >= self.parallel_limit() or any(
                t["lease"]["device"] == device and t.get("slot", "local") == slot
                for t in active
            ):
                return None
            if any(
                t["state"] == "waiting" and t["cause"] == "quota" and t["next"] > now
                for t in tasks
            ):
                return None
            for t in tasks:
                if not compatible(t, capabilities):
                    continue
                if limited(t) and not self.settings()["limited_vision_enabled"]:
                    continue
                if t["state"] != "queued" or not allowed(t["build"]):
                    continue
                t.update(
                    state="running",
                    device=device,
                    slot=slot,
                    cause="",
                    message="",
                    attempt=t["attempt"] + 1,
                    updated=now,
                    lease=dict(id=uid(), device=device, expires=now + 30),
                )
                self.put("task", t)
                return t
        return None

    def owns(self, t, current):
        return (
            current["lease"]
            and t["lease"]
            and current["lease"]["id"] == t["lease"]["id"]
        )

    def valid(self, t):
        now = self.get(t["id"])
        return bool(
            self.owns(t, now)
            and now["state"] == "running"
            and now["lease"]["expires"] > time.time()
        )

    def renew(self, t):
        with self.tx():
            if not self.valid(t):
                return False
            current = self.get(t["id"])
            current["lease"]["expires"] = time.time() + 30
            self.put("task", current)
            return True

    def save(self, t):
        with self.tx():
            if not self.valid(t):
                raise Conflict("任务已停止或租约已失效")
            t["updated"] = time.time()
            t["lease"] = self.get(t["id"])["lease"] if t["state"] == "running" else None
            self.put("task", t)

    def suspend(self, t, cause, detail, delay=0):
        t.update(
            state="waiting" if delay else "blocked",
            cause=cause,
            message=detail,
            next=time.time() + delay,
        )
        self.save(t)

    def control(self, key, verb):
        with self.tx():
            t = self.get(key)
            remote = t.get("runner")
            active = t["state"] in ("running", "pausing") if remote else t["lease"]
            if remote and t["state"] == "cancelling" and verb == "cancel":
                # The device may never come back. Its later reports are refused.
                t.update(
                    state="cancelled",
                    message="已取消，未等设备确认",
                    command=None,
                    updated=time.time(),
                )
                self.put("task", t)
                return t
            if t["state"] in FINAL or t["state"] == "cancelling":
                raise Conflict("任务已经结束")
            if verb == "pause":
                t.update(
                    state="pausing" if active or remote else "paused",
                    message="手动暂停",
                    cause="manual",
                )
            elif verb == "cancel":
                t.update(
                    state="cancelling" if active or remote else "cancelled",
                    message="正在通知设备取消" if remote else "已取消",
                    cause="manual",
                )
            elif verb == "resume" and not active:
                p = self.find("project", t["project"])
                if not allowed(p) or any(
                    t["build"][k] != p[k] for k in ("url", "version", "width", "height")
                ):
                    raise Conflict("当前环境或安全策略与原计划不兼容")
                if (
                    t["build"]["policy"] != p["policy"]
                    or t["build"]["masks"] != p["masks"]
                ):
                    raise Conflict("数据边界已变更，请按新策略另建计划")
                if t.get("cause") == "consecutive_skips":
                    t.pop("skipped", None)
                t.update(state="queued", message="", cause="", build=p, stale=0)
            else:
                raise Conflict("当前状态不支持此操作")
            if remote:
                t["command"] = {"id": uid(), "verb": verb}
            t["updated"] = time.time()
            self.put("task", t)
            return t

    def release(self, t):
        with self.tx():
            row = self.get(t["id"])
            if not self.owns(t, row):
                return
            row.update(
                lease=None,
                state={"pausing": "paused", "cancelling": "cancelled"}.get(
                    row["state"], "blocked"
                ),
            )
            if row["state"] == "blocked":
                row.update(cause="device", message="执行端中断，等待核对")
            self.put("task", row)

    def receipt(self, t, action_id):
        """Commit a single matching receipt without ever undoing a concurrent stop."""
        with self.tx():
            cur = self.get(t["id"])
            if (
                not self.owns(t, cur)
                or cur["lease"]["expires"] <= time.time()
                or (cur["pending"] or {}).get("id") != action_id
            ):
                raise Conflict("执行代号或动作回执失效")
            if t["events"][-1]["id"] != action_id or len(cur["events"]) + 1 != len(
                t["events"]
            ):
                raise Conflict("动作序号不连续")
            if cur["state"] != "running":
                for field in ("state", "message", "cause"):
                    t[field] = cur[field]
            t.update(lease=cur["lease"], pending=None, updated=time.time())
            self.put("task", t)
