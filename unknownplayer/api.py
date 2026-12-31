"""Loopback UI API. Remote workers are not exposed in the single-host build."""

import asyncio
import secrets
import socket
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import Field, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .analysis import (
    assessment,
    carries_feedback,
    comparison,
    markdown,
    segment_stats,
    validate_report,
)
from .feedback_review import Verdict, feedback_checks, save_verdict
from .gateway import Subscription, Unavailable
from .grouping import Groupings
from .hub import Hub, relay_request
from .habits import CAPABILITY as HABITS
from .human import Humans, Invitation, Remark
from .lan import MARK, Lan
from .patience import ledger
from .relay import CENTER, USER, Outgoing
from .runner import Membership
from .schema import (
    DIMENSIONS,
    MAX_PLAYERS,
    Action,
    ExecutionSettings,
    Identity,
    Persona,
    Plan,
    Project,
    Record,
)
from .store import Conflict, Store, allowed, prevents_restart
from .vision import (
    FRAME,
    PERSONAL,
    PERSONAL_FEEDBACK,
    available,
    limited,
    personal_feedback,
    view_files,
    views,
)
from .worker import Worker

TASK_FIELDS = {
    "id",
    "plan",
    "player_policy",
    "feedback_source",
    "habits",
    "vision_policy",
    "allow_look",
    "project",
    "build",
    "player",
    "state",
    "phase",
    "message",
    "cause",
    "slot",
    "required",
    "device",
    "owner",
    "attempt",
    "created",
    "updated",
    "target",
    "runner",
    "seconds",
    "wall",
    "preview",
    "observed",
    "finish",
    "mode",
    "goal",
    "max_steps",
    "minutes",
    "model",
    "first_intent",
    "parent",
    "prior_steps",
    "prior_seconds",
    "next",
    "verified_at",
    "reopened_at",
}
EVENT_FIELDS = set(Action.model_fields) | {
    "seq",
    "id",
    "device",
    "project",
    "player",
    "revision",
    "time",
    "before",
    "after",
    "changed",
    "outcome",
    "elapsed",
    "played",
    "attempt",
    "requested_kind",
    "forced_continue",
    "forced_reason",
    "input_sent",
    "model",
    "scene",
    "memory_status",
    "memory_version",
    "memory_used",
    "memory_revises",
    "recalled",
    "segment_start",
    "decision",
    "response_to",
    "outside_clear",
}


def _pick(row, fields):
    return {k: row[k] for k in fields if k in row}


def view_info(task, record, root):
    if not limited(task):
        return {"view_status": "disabled"}
    view = record.get("vision")
    status = (
        "pending"
        if task.get("runner") and task["state"] not in {"done", "cancelled", "failed"}
        else "missing"
    )
    if not view:
        return {"view_status": status}
    if view["file"] in task.get("missing_views", []):
        status = "missing"
    if root is not None and available(root / "frames" / task["id"], record):
        status = "ready"
    return {
        "view_status": status,
        "vision": _pick(view, ("file", "before", "size", "regions", "attempt")),
    }


def public_events(task, root=None):
    for index, event in enumerate(task["events"]):
        row = _pick(event, EVENT_FIELDS)
        row.update(view_info(task, event, root))
        row["assessment"] = assessment(task, index)
        if event.get("timing_ms"):
            row["timing_ms"] = _pick(
                event["timing_ms"],
                (
                    "capture",
                    "inference",
                    "preflight",
                    "execution",
                    "settle",
                    "readback",
                    "simulated",
                ),
            )
        if carries_feedback(task, event):
            row["feedback"] = _pick(
                event["feedback"],
                ("event", "event_id", "result", "progress", "evidence"),
            )
        yield row


class Control(Record):
    verb: Literal["pause", "resume", "cancel"]


class LanChange(Record):
    open: bool | None = None
    password: str | None = Field(None, min_length=8, max_length=200)


class Join(Record):
    center: str = Field(max_length=200)
    code: str = Field(max_length=20)
    provider: Literal["codex", "claude"]
    budget_usd: float | None = Field(None, gt=0, le=1000)
    max_parallel: int = Field(1, ge=1, le=MAX_PLAYERS)


class Pause(Record):
    paused: bool


class Description(Record):
    project: Identity
    description: str = Field(min_length=2, max_length=400)


def create_app(root, run=True, *, restart_token=None, on_restart=None, lan_port=18738):
    db = Store(root)
    provider = Subscription(db)
    groupings = Groupings(db, provider)
    worker = Worker(db, provider, on_final=groupings.after_task)

    hub = Hub(db, on_final=groupings.after_task)
    lan = Lan(db, hub, lan_port)
    membership = Membership(root)
    humans = Humans(db)

    async def probe():
        with suppress(Unavailable):
            await provider.check()

    @asynccontextmanager
    async def lifespan(app):
        jobs = []
        if run:
            db.recover()
            groupings.recover()
            humans.recover()
            jobs = [asyncio.create_task(worker.run()), asyncio.create_task(probe())]
            await lan.restore()
            membership.start()
        try:
            yield
        finally:
            await humans.close()
            await lan.close()
            await membership.stop()
            for task in jobs:
                task.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            await groupings.close()
            db.db.close()

    api = FastAPI(
        title="UnknownPlayer",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    api.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"]
    )

    api.state.lan = lan
    api.state.membership = membership
    lan.app = api

    @api.middleware("http")
    async def local(request: Request, next_handler):
        if request.method != "GET" and request.headers.get("x-workbench") != "local":
            return JSONResponse({"detail": "仅限本机工作台"}, 403)
        # A shared workbench's join button opens this page. Nothing else may cross over.
        opening = (
            request.method == "GET"
            and request.url.path == "/"
            and request.headers.get("sec-fetch-mode") == "navigate"
            and request.headers.get("sec-fetch-dest") == "document"
        )
        if request.headers.get("sec-fetch-site") == "cross-site" and not opening:
            return JSONResponse({"detail": "禁止跨站访问"}, 403)
        if worker.stopping and request.method != "GET":
            return JSONResponse({"detail": "工作台正在重启，请稍后重试"}, 503)
        resp = await next_handler(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'"
        )
        if request.url.path.startswith("/v1"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @api.exception_handler(Conflict)
    async def problem(_, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    @api.exception_handler(Unavailable)
    async def unavailable(_, exc):
        return JSONResponse({"detail": str(exc)}, 503)

    @api.exception_handler(RequestValidationError)
    @api.exception_handler(ValidationError)
    async def invalid(_, exc):
        issue = exc.errors()[0]
        return JSONResponse(
            {"detail": "请检查输入 · " + issue["msg"].removeprefix("Value error, ")},
            422,
        )

    def public(t):
        row = _pick(t, TASK_FIELDS)
        row["player_policy"] = t.get("player_policy", "classic")
        row["vision_policy"] = t.get("vision_policy", "full")
        row["allow_look"] = t.get("allow_look", False)
        row["segment"] = segment_stats(t)
        row["patience"] = ledger(t)
        row["events"] = list(public_events(t, db.root))
        row["rejections"] = [
            {
                **_pick(
                    r,
                    (
                        "kind",
                        "decision",
                        "attempt",
                        "x",
                        "y",
                        "end_x",
                        "end_y",
                        "reason",
                        "input_sent",
                    ),
                ),
                **view_info(t, r, db.root),
            }
            for r in t.get("rejections", [])
        ]
        last = t.get("decision_view")
        unused = list(t.get("unused_views", []))
        if last and t["state"] != "running":
            unused.append(last)
        row["unused_views"] = [view_info(t, {"vision": v}, db.root) for v in unused]
        if not last and (row["events"] or row["rejections"]):
            latest = max(
                (group[-1] for group in (row["events"], row["rejections"]) if group),
                key=lambda r: r.get("decision", 0),
            )
            row["view_status"] = latest["view_status"]
        else:
            row["view_status"] = (
                view_info(t, {"vision": last}, db.root)["view_status"]
                if last or not limited(t) or t.get("runner")
                else "waiting"
            )
        row["memory"] = [
            _pick(
                m,
                (
                    "event",
                    "text",
                    "emotion",
                    "scene",
                    "status",
                    "version",
                    "belief_id",
                    "supersedes",
                    "source_id",
                ),
            )
            for m in t["memory"]
        ]
        row["report"] = (
            validate_report(t, t["report"], db.root) if t["report"] else None
        )
        return row

    @api.get("/v1/health")
    async def health():
        return {"app": "UnknownPlayer"}

    @api.post("/v1/launcher/restart")
    async def restart(request: Request):
        if (
            not on_restart
            or not restart_token
            or not secrets.compare_digest(
                request.headers.get("x-launcher", "").encode(), restart_token.encode()
            )
        ):
            raise HTTPException(403, "请使用当前工作台的启动器")
        # No await between the idle check and closing admission to the worker.
        if (
            worker.running
            or membership.busy
            or groupings.jobs
            or provider.gate.locked()
            or humans.busy
            or any(prevents_restart(t) for t in db.tasks())
        ):
            return {"status": "busy"}
        worker.stopping = True
        on_restart()
        return {"status": "stopping"}

    def overview(key, tasks):
        result = comparison(tasks)
        result["grouping"] = groupings.status(key, tasks, result["findings"])
        return result

    @api.get("/v1/state")
    async def state(request: Request):
        tasks = [public(t) for t in db.tasks()]
        here = MARK.decode() not in request.headers
        return dict(
            membership=membership.status() if here else None,
            supports_unlimited_time=True,
            supports_player_policy=True,
            supports_vision_policy=True,
            personal_feedback_capability=PERSONAL_FEEDBACK,
            habits_capability=HABITS,
            limited_vision_enabled=db.settings()["limited_vision_enabled"],
            max_parallel=db.parallel_limit(),
            parallel_ceiling=MAX_PLAYERS,
            provider=db.settings()["provider"],
            budget_usd=db.settings()["budget_usd"],
            spent_usd=db.spent(),
            # Pages opened from another computer can't change how this one is reached.
            local=here,
            lan=lan.status(),
            devices=hub.devices(),
            relay_waiting=len(hub.relay.waiting()),
            projects=db.projects(),
            players=db.all("player"),
            audits={p["id"]: db.recent_audit(p["id"]) for p in db.projects()},
            tasks=tasks,
            plans=list(reversed(db.all("plan"))),
            model=provider.model,
            subscription=provider.status,
            dimensions=DIMENSIONS,
            comparisons={
                p["id"]: overview(p["id"], [t for t in tasks if t["plan"] == p["id"]])
                for p in db.all("plan")
            },
        )

    @api.post("/v1/settings")
    async def save_settings(settings: ExecutionSettings):
        saved = db.set_settings(settings)
        if "provider" in settings.model_fields_set:
            with suppress(Unavailable):
                await provider.check()
        return saved

    @api.post("/v1/lan")
    async def lan_switch(change: LanChange):
        if change.password is not None:
            lan.access.set_password(change.password)
        if change.open is True:
            await lan.open()
        elif change.open is False:
            await lan.close(remember=True)
        return lan.status()

    @api.post("/v1/membership/join")
    async def join(item: Join):
        if lan.status()["address"] == item.center.rstrip("/"):
            raise Conflict("这就是本机的工作台，不用加入")
        await membership.join(
            item.center.rstrip("/"),
            item.code,
            socket.gethostname()[:48] or "未命名设备",
            ExecutionSettings(
                provider=item.provider,
                budget_usd=item.budget_usd,
                max_parallel=item.max_parallel,
            ),
        )
        return membership.status()

    @api.post("/v1/membership/leave")
    async def leave():
        await membership.leave()
        return membership.status()

    @api.post("/v1/devices/code")
    async def device_code():
        if not lan.status()["open"]:
            raise Conflict("请先开启局域网接入")
        return hub.new_code()

    @api.post("/v1/devices/{key}/remove")
    async def remove_device(key: Identity):
        hub.remove(key)
        return {"devices": hub.devices()}

    @api.get("/v1/human")
    async def human_records():
        return humans.view()

    @api.post("/v1/human")
    async def human_start(item: Invitation):
        row = humans.start(item)
        return {"id": row["id"]}

    @api.get("/v1/human/{key}")
    async def human_record(key: Identity):
        row = db.find("human", key)
        if not row:
            raise HTTPException(404)
        return row

    @api.get("/v1/human/compare/{plan}")
    async def human_compare(plan: Identity, group: Literal["tune", "check"] = "tune"):
        return await asyncio.to_thread(humans.against, plan, group)

    @api.post("/v1/human/{key}/why")
    async def human_why(key: Identity, item: Remark):
        return {"id": humans.remark(key, item)["id"]}

    @api.post("/v1/human/{key}/delete")
    async def human_delete(key: Identity):
        await humans.delete(key)
        return {"ok": True}

    @api.get("/v1/relay")
    async def relay():
        return hub.relay.view()

    @api.post("/v1/relay/send")
    async def relay_send(item: Outgoing):
        return hub.relay.send(USER, item)

    @api.post("/v1/relay/pause")
    async def relay_pause(change: Pause):
        hub.relay.pause(change.paused)
        return hub.relay.view()

    @api.get("/v1/relay/files/{key}/{name}")
    async def relay_file(key: Identity, name: str):
        # Always a download: an attachment is never opened as a page of this site.
        return FileResponse(
            hub.relay.file(USER, key, name),
            media_type="application/octet-stream",
            filename=name,
        )

    @api.post("/v1/relay/agent/{verb}")
    async def relay_agent(verb: str, request: Request):
        return await relay_request(hub.relay, CENTER, verb, request)

    @api.post("/v1/subscription")
    async def check():
        return {"status": await provider.check()}

    @api.post("/v1/projects")
    async def save_project(project: Project):
        return db.set_project(project)

    @api.post("/v1/players")
    async def save_player(player: Persona):
        return db.set_player(player)

    @api.post("/v1/players/parse")
    async def parse(form: Description):
        project = db.find("project", form.project)
        if not project or not allowed(project):
            raise Conflict("项目策略不允许使用订阅模型")
        return await provider.persona(form.description, project)

    @api.post("/v1/plans/{key}/publish")
    async def publish(key: Identity, plan: Plan):
        if worker.stopping:
            raise HTTPException(503, "工作台正在重启，请稍后重试")
        return db.publish(plan.model_copy(update={"id": key}), key)

    @api.post("/v1/tasks/{key}/control")
    async def control(key: Identity, change: Control):
        if worker.stopping:
            raise HTTPException(503, "工作台正在重启，请稍后重试")
        task = db.control(key, change.verb)
        if task["state"] == "cancelled":
            groupings.after_task(task["plan"])
        return public(task)

    @api.post("/v1/reports/{key}/group")
    async def group_report(key: Identity):
        return groupings.start(key)

    @api.get("/v1/frames/{key}/{name}")
    async def frame(key: Identity, name: str):
        t = db.get(key)
        if name == "live.png":
            if key in worker.live:
                img, ts = worker.live[key]
                return Response(
                    img, media_type="image/png", headers={"X-Observed-At": str(ts)}
                )
            name = t.get("preview") or ""
        if not FRAME.fullmatch(name):
            raise HTTPException(404)
        if name.count("-") > 1 and (not limited(t) or name not in view_files(t)):
            raise HTTPException(404)
        path = db.root / "frames" / key / name
        if PERSONAL.fullmatch(name):
            view = next((v for v in views(t) if v["file"] == name), None)
            if not available(path.parent, {"vision": view}):
                raise HTTPException(404)
        if not path.is_file() or path.is_symlink():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/png")

    def reported_task(key, task_id):
        task = db.find("task", task_id)
        if not task or task["plan"] != key or not task.get("report"):
            raise HTTPException(404)
        return task

    @api.get("/v1/reports/{key}/feedback/{task_id}")
    def feedback_review(key: Identity, task_id: Identity):
        return feedback_checks(db, reported_task(key, task_id))

    @api.post("/v1/reports/{key}/feedback/{task_id}")
    def mark_feedback(key: Identity, task_id: Identity, verdict: Verdict):
        return save_verdict(db, reported_task(key, task_id), verdict)

    @api.get("/v1/reports/{key}")
    async def get_report(key: Identity):
        plan = db.find("plan", key)
        if not plan:
            raise HTTPException(404)
        tasks = []
        for task in db.tasks(key):
            row = public(task)
            if row["report"] and personal_feedback(task):
                row["report"]["feedback_checks"] = await asyncio.to_thread(
                    feedback_checks, db, task
                )
            tasks.append(row)
        return {
            **comparison(tasks),
            "plan": plan,
            "tasks": tasks,
            "source": "AI 模拟体验",
        }

    @api.get("/v1/export/{key}")
    async def export(key: Identity):
        data = await get_report(key)
        return Response(
            markdown(data["plan"], data["tasks"]),
            media_type="text/markdown",
            headers={
                "Content-Disposition": f'attachment; filename="UnknownPlayer-{key}.md"'
            },
        )

    dist = Path(__file__).resolve().parents[1] / "dist"
    if dist.exists():
        api.mount("/", StaticFiles(directory=dist, html=True))
    return api
