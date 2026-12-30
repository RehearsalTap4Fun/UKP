"""The shared workbench's side of remote devices.

A device pairs once, then calls in to fetch tasks and hand back progress. While it
holds a task its own copy leads, and the workbench keeps a mirror plus one pending
command. This app is served on a separate port and has no other routes.
"""

import hmac
import json
import re
import secrets
import time
from hashlib import sha256
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .relay import SEND_LIMIT, Relay
from .schema import Identity, Name, uid
from .store import FINAL, Conflict, allowed
from .vision import (
    FRAME,
    PERSONAL,
    available,
    compatible,
    ellipse,
    inside,
    limited,
    region_limit,
    view_files,
    views,
)

PROTOCOL = 1
CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_SECONDS = 600
CODE_TRIES = 5
ONLINE_SECONDS = 20
FRAME_LIMIT = 10_000_000
BODY_LIMIT = 20_000_000
PNG = b"\x89PNG\r\n\x1a\n"
STATES = FINAL | {"queued", "running", "waiting", "paused", "blocked"}
STATES |= {"pausing", "cancelling"}

# What a device may report. The plan, player and game stay as published here.
REPORTED = {
    "state",
    "phase",
    "message",
    "cause",
    "attempt",
    "events",
    "memory",
    "recall_stats",
    "seconds",
    "wall",
    "preview",
    "observed",
    "pending",
    "report",
    "review",
    "finish",
    "first_intent",
    "stale",
    "stale_ms",
    "stale_count",
    "skipped",
    "skipped_ms",
    "skipped_count",
    "rejections",
    "unused_views",
    "decision_view",
    "missing_views",
    "cutoff_ms",
    "provider",
    "model",
    "call_model",
    "next",
    "verified_at",
}


class Loose(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Pairing(Loose):
    protocol: int
    code: str = Field(max_length=20)
    name: Name


class DeviceStatus(Loose):
    provider: Literal["codex", "claude"]
    capabilities: list[Identity] = Field(default_factory=lambda: ["web"], max_length=32)
    subscription: str = Field("", max_length=80)
    budget_usd: float | None = None
    spent_usd: float = 0
    max_parallel: int = 1
    running: int = 0


class Sync(Loose):
    protocol: int
    free: int = Field(ge=0, le=24)
    known: list[Identity] = Field(max_length=5000)
    # Project id to the game version this device serves at its own address.
    games: dict[Identity, str] = {}
    status: DeviceStatus


class Snapshot(Loose):
    task: dict[str, Any]
    ack: str = Field("", max_length=80)


def check_views(task, row, folder):
    """Do not let delayed syncs reassign the evidence of a committed decision."""
    if not limited(task):
        if any(views(row)):
            raise HTTPException(422, "完整视野任务不接受个人视图")
        return
    w, h = task["build"]["width"], task["build"]["height"]
    radii = ellipse((w, h), (0.5, 0.5))[2:]
    limit = region_limit(task["player"]["reading"])
    try:
        seen = set()
        for view in views(row):
            name = view["file"]
            if (
                not PERSONAL.fullmatch(name)
                or name in seen
                or view["before"] != name.replace("-view-", "-before-")
                or not name.endswith("-" + view["id"] + ".png")
                or type(view["attempt"]) is not int
                or view["attempt"] < 1
                or not re.fullmatch("[0-9a-f]{64}", view["digest"])
                or view["size"] != [w, h]
                or not 1 <= len(view["regions"]) <= limit
            ):
                raise ValueError
            seen.add(name)
            for x, y, rx, ry in view["regions"]:
                if not all(type(v) is int for v in (x, y, rx, ry)) or not (
                    0 <= x < w and 0 <= y < h and (rx, ry) == radii
                ):
                    raise ValueError
        for event in row["events"]:
            v = event["vision"]
            seq = event["seq"]
            if (
                v["id"] != event["id"]
                or v["attempt"] != event["attempt"]
                or v["file"] != f"{seq:04d}-view-{event['id']}.png"
                or v["before"] != event["before"]
                or event["after"] != f"{seq:04d}-after.png"
                or event["player"] != task["player"]["id"]
                or event["input_sent"]
                is not (event["kind"] in ("click", "nickname", "drag", "scroll"))
            ):
                raise ValueError
            if event["kind"] == "look" and not (task["allow_look"] and v["can_look"]):
                raise ValueError
            if event["kind"] in ("click", "nickname", "drag"):
                clear = inside(v["size"], v["regions"], event["x"], event["y"])
                if event["kind"] == "click":
                    if event["outside_clear"] is not (not clear):
                        raise ValueError
                elif not clear or (
                    event["kind"] == "drag"
                    and not inside(
                        v["size"], v["regions"], event["end_x"], event["end_y"]
                    )
                ):
                    raise ValueError
        if any(
            r["vision"]["attempt"] != r["attempt"] for r in row.get("rejections", [])
        ):
            raise ValueError
        names = view_files(row)
        missing = set(row.get("missing_views", []))
        if not missing.issubset(names):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        raise HTTPException(422, "个人视图与回执不匹配")
    for field in ("events", "rejections", "unused_views"):
        old = task.get(field, [])
        if row.get(field, [])[: len(old)] != old:
            raise HTTPException(409, "不能改写已提交的记录")
    if any(not (folder / name).is_file() for name in names - missing):
        raise HTTPException(409, "个人视图尚未传完")
    if any(
        not available(folder, {"vision": v})
        for v in views(row)
        if v["file"] not in missing
    ):
        raise HTTPException(409, "个人视图与回执不符")


def digest(token):
    return sha256(token.encode("utf8")).hexdigest()


def loopback(url):
    host = (urlsplit(url).hostname or "").lower()
    return host in ("localhost", "::1") or host.startswith("127.")


def checked(task):
    """Reports are read back as file names and numbers, so check those shapes."""
    row = {k: v for k, v in task.items() if k in REPORTED}
    events = row.get("events")
    if row.get("state") not in STATES or not isinstance(events, list):
        raise ValueError("任务状态无效")
    if not isinstance(row.get("rejections", []), list) or not isinstance(
        row.get("unused_views", []), list
    ):
        raise ValueError("尝试记录无效")
    for refusal in row.get("rejections", []):
        if (
            not isinstance(refusal, dict)
            or type(refusal.get("decision")) is not int
            or refusal.get("input_sent") is not False
            or not isinstance(refusal.get("reason"), str)
            or not all(
                type(refusal.get(k)) in (float, int) and 0 <= refusal[k] <= 1
                for k in ("x", "y")
            )
        ):
            raise ValueError("拦截记录无效")
    for i, e in enumerate(events, 1):
        if not isinstance(e, dict) or e.get("seq") != i:
            raise ValueError("动作序号不连续")
        if not all(FRAME.fullmatch(str(e.get(k))) for k in ("before", "after")):
            raise ValueError("画面文件名无效")
    if row.get("preview") and not FRAME.fullmatch(str(row["preview"])):
        raise ValueError("画面文件名无效")
    if not isinstance(row.get("memory"), list) or not isinstance(
        row.get("seconds"), (int, float)
    ):
        raise ValueError("任务记录无效")
    return row


class Hub:
    def __init__(self, db, on_final=None):
        self.db = db
        self.on_final = on_final
        self.relay = Relay(db)
        self.code = None
        # Only what the page shows. A restart relearns it from the next call.
        self.status = {}

    def devices(self):
        now = time.time()
        rows = []
        for d in self.db.all("device"):
            seen = self.status.get(d["id"], {})
            rows.append(
                dict(
                    id=d["id"],
                    name=d["name"],
                    created=d["created"],
                    online=now - seen.get("time", 0) < ONLINE_SECONDS,
                    last_seen=seen.get("time"),
                    **seen.get("status", {}),
                )
            )
        return rows

    def new_code(self):
        text = "".join(secrets.choice(CODE_LETTERS) for _ in range(8))
        self.code = dict(text=text, expires=time.time() + CODE_SECONDS, tries=0)
        return dict(code=text, expires=self.code["expires"])

    def pair(self, item):
        code = self.code
        if not code or code["expires"] < time.time():
            raise HTTPException(403, "没有可用的配对码，请在工作台重新生成")
        given = item.code.replace("-", "").strip().upper()
        if not hmac.compare_digest(given.encode(), code["text"].encode()):
            code["tries"] += 1
            if code["tries"] >= CODE_TRIES:
                self.code = None
            raise HTTPException(403, "配对码不正确")
        self.code = None
        token = secrets.token_urlsafe(32)
        row = dict(id=uid(), name=item.name, token=digest(token), created=time.time())
        with self.db.tx():
            self.db.put("device", row)
        return dict(id=row["id"], token=token)

    def authorize(self, request):
        kind, _, token = request.headers.get("authorization", "").partition(" ")
        if kind == "Bearer" and token:
            found = digest(token)
            for d in self.db.all("device"):
                if hmac.compare_digest(d["token"], found):
                    return d
        raise HTTPException(401, "设备未配对或已被移除")

    def remove(self, key):
        with self.db.tx():
            if not self.db.find("device", key):
                raise Conflict("没有此设备")
            self.db.db.execute(
                "DELETE FROM objects WHERE kind='device' AND id=?", (key,)
            )
            for t in self.db.tasks():
                if t["state"] in FINAL or key not in (t.get("runner"), t.get("target")):
                    continue
                # Its save stays on that device, so a started run can't move here.
                cancel = bool(t.get("runner")) or t["state"] == "cancelling"
                t.update(
                    state="cancelled" if cancel else "paused",
                    message="设备已移除",
                    cause="device",
                    target="local",
                    command=None,
                    updated=time.time(),
                )
                self.db.put("task", t)
        self.status.pop(key, None)

    def refusal(self, t, games, capabilities):
        if limited(t) and not self.db.settings()["limited_vision_enabled"]:
            return "有限视野实验已关闭，暂停派发"
        if not compatible(t, capabilities):
            return "设备不支持所需的视野或执行能力，请更新设备或另选设备"
        project = t["project"]
        if project in games:
            if games[project] != t["build"]["version"]:
                return (
                    f"设备上的游戏版本是 {games[project]}，"
                    f"与计划的 {t['build']['version']} 不同"
                )
        elif loopback(t["build"]["url"]):
            return f"游戏地址只在工作台这台电脑可用，请在设备上为 {project} 设置地址"
        return ""

    def sync(self, device, item):
        key, known = device["id"], set(item.known)
        self.status[key] = dict(time=time.time(), status=item.status.model_dump())
        offers, commands, projects = [], [], {}
        free = item.free
        with self.db.tx():
            tasks = self.db.tasks()
            for t in tasks:
                if t.get("runner") == key and t["state"] not in FINAL:
                    # A lost reply leaves a task the device never heard of. Offer it again.
                    if t["id"] not in known:
                        reason = self.refusal(t, item.games, item.status.capabilities)
                        if reason:
                            if t["message"] != reason:
                                t["message"] = reason
                                self.db.put("task", t)
                            continue
                        offers.append(t)
                        free -= 1
                    elif t.get("command"):
                        commands.append({"task": t["id"], **t["command"]})
                    projects[t["project"]] = self.db.find("project", t["project"])
            for t in tasks:
                if free <= 0:
                    break
                if (
                    t["state"] != "queued"
                    or t.get("runner")
                    or t.get("target", "local") not in (key, "any")
                    or not allowed(t["build"])
                ):
                    continue
                reason = self.refusal(t, item.games, item.status.capabilities)
                if reason:
                    if t["target"] == key and t["message"] != reason:
                        t["message"] = reason
                        self.db.put("task", t)
                    continue
                t.update(runner=key, message="已派给" + device["name"], command=None)
                t["updated"] = time.time()
                self.db.put("task", t)
                offers.append(t)
                projects[t["project"]] = self.db.find("project", t["project"])
                free -= 1
        plans = {t["plan"]: self.db.find("plan", t["plan"]) for t in offers}
        # A task the device still holds, but which ended or was taken away here.
        mine = {t["id"] for t in tasks if t.get("runner") == key}
        ended = {t["id"] for t in tasks if t["state"] in FINAL}
        return dict(
            tasks=offers,
            plans=list(plans.values()),
            projects=list(projects.values()),
            commands=commands,
            gone=[k for k in item.known if k not in mine or k in ended],
        )

    def held(self, device, key):
        t = self.db.find("task", key)
        if not t or t.get("runner") != device["id"]:
            raise HTTPException(410, "任务不再由此设备执行")
        return t

    def snapshot(self, device, key, item):
        try:
            row = checked(item.task)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        with self.db.tx():
            t = self.held(device, key)
            if t["state"] in FINAL:
                # A reply may be lost after the last report. Never reopen the task.
                return {"state": t["state"]}
            if len(row["events"]) < len(t["events"]):
                raise HTTPException(409, "进度比工作台的记录旧")
            check_views(t, row, self.db.root / "frames" / key)
            for key_to_clear in ("decision_view", "skipped", "missing_views"):
                if key_to_clear not in row:
                    t.pop(key_to_clear, None)
            command = t.get("command")
            if command and command["id"] != item.ack and row["state"] not in FINAL:
                for field in ("state", "message", "cause"):
                    row[field] = t[field]
            else:
                command = None
            t.update(
                row,
                command=command,
                device="device:" + device["id"],
                lease=None,
                updated=time.time(),
            )
            self.db.put("task", t)
        if t["state"] in FINAL and self.on_final:
            self.on_final(t["plan"])
        return {"state": t["state"]}

    def frame(self, device, key, name, data):
        t = self.held(device, key)
        if not FRAME.fullmatch(name) or not data.startswith(PNG):
            raise HTTPException(422, "画面文件无效")
        if t["state"] in FINAL:
            return
        folder = self.db.root / "frames" / t["id"]
        folder.mkdir(parents=True, exist_ok=True)
        if name.count("-") > 1 and not limited(t):
            raise HTTPException(422, "完整视野任务不接受个人视图")
        if limited(t) and (folder / name).is_file():
            if (folder / name).read_bytes() != data:
                raise HTTPException(409, "不能覆盖已有视图")
            return
        temp = folder / (name + ".new")
        temp.write_bytes(data)
        temp.replace(folder / name)


async def relay_request(relay, party, verb, request):
    """A malformed request is refused, whichever port it came in on."""
    try:
        data = json.loads(await body(request, SEND_LIMIT))
        return relay.agent(party, verb, data if isinstance(data, dict) else {})
    except ValueError:
        raise HTTPException(422, "请求内容无效")


async def body(request, limit):
    data = bytearray()
    async for part in request.stream():
        data += part
        if len(data) > limit:
            raise HTTPException(413, "内容过大")
    return bytes(data)


def create_hub_app(hub):
    """Every route except pairing requires a device token. No page is served."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(Conflict)
    async def problem(_, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    async def read(request, shape, limit):
        try:
            item = shape.model_validate(json.loads(await body(request, limit)))
        except ValueError:
            raise HTTPException(422, "请求内容无效")
        if getattr(item, "protocol", PROTOCOL) != PROTOCOL:
            raise HTTPException(426, "设备与工作台的程序版本不同，请都更新到最新")
        return item

    @app.post("/v1/device/pair")
    async def pair(request: Request):
        return hub.pair(await read(request, Pairing, 2000))

    @app.post("/v1/device/sync")
    async def sync(request: Request):
        device = hub.authorize(request)
        return hub.sync(device, await read(request, Sync, 500_000))

    @app.post("/v1/device/leave")
    async def leave(request: Request):
        hub.remove(hub.authorize(request)["id"])
        return {"ok": True}

    @app.post("/v1/device/relay/{verb}")
    async def relay(verb: str, request: Request):
        device = hub.authorize(request)
        return await relay_request(hub.relay, device["id"], verb, request)

    @app.put("/v1/device/tasks/{key}")
    async def snapshot(key: Identity, request: Request):
        device = hub.authorize(request)
        return hub.snapshot(device, key, await read(request, Snapshot, BODY_LIMIT))

    @app.put("/v1/device/tasks/{key}/frames/{name}")
    async def frame(key: Identity, name: str, request: Request):
        device = hub.authorize(request)
        hub.held(device, key)
        hub.frame(device, key, name, await body(request, FRAME_LIMIT))
        return {"ok": True}

    return app
