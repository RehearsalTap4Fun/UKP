"""Plan-local, text-only grouping of findings. Raw reports are never rewritten."""

import asyncio
import logging
from hashlib import sha256

from .analysis import comparison, validate_report
from .gateway import Unavailable
from .store import FINAL, Conflict, allowed, dump

log = logging.getLogger(__name__)


def signature(findings):
    # Indexes are meaningful only for this ordered, evidence-checked snapshot.
    return sha256(dump(findings).encode("utf8")).hexdigest()


def model_rows(findings):
    players = {}
    return [
        {
            "id": index,
            "player": players.setdefault(f["task"], len(players) + 1),
            **{
                field: f[field]
                for field in (
                    "title",
                    "severity",
                    "evidence",
                    "inference",
                    "alternative",
                    "suggestion",
                )
            },
        }
        for index, f in enumerate(findings)
    ]


def can_group(findings):
    # comparison() has already selected one completed task per player.
    seen = {}
    for f in findings:
        positive = f["severity"] == "正向反馈"
        if seen.setdefault(positive, f["task"]) != f["task"]:
            return True
    return False


def checked_groups(answer, findings):
    """Only accept disjoint groups with real references and a single polarity."""
    groups = answer.get("groups") if isinstance(answer, dict) else None
    if not isinstance(groups, list):
        raise TypeError("invalid groups")
    used = set()
    result = []
    for group in groups:
        if not isinstance(group, dict):
            raise TypeError("invalid group")
        title, members = group.get("title"), group.get("members")
        if (
            not isinstance(title, str)
            or not 0 < len(title.strip()) <= 80
            or not isinstance(members, list)
            or any(type(i) is not int or not 0 <= i < len(findings) for i in members)
            or len(set(members)) != len(members)
            or used.intersection(members)
            or len({findings[i]["task"] for i in members}) < 2
            or len({findings[i]["severity"] == "正向反馈" for i in members}) != 1
        ):
            raise ValueError("invalid or conflicting finding references")
        used.update(members)
        result.append({"title": title.strip(), "members": sorted(members)})
    return result


class Groupings:
    def __init__(self, db, provider):
        self.db = db
        self.provider = provider
        self.jobs = {}

    def _save(self, key, state, **data):
        with self.db.tx():
            self.db.put("grouping", dict(id=key, state=state, **data))

    def status(self, key, tasks, findings):
        """Read only. Opening or polling a historical report never starts a job."""
        stored = self.db.find("grouping", key) or {}
        if not tasks or any(t["state"] not in FINAL for t in tasks):
            return {
                "state": "pending" if stored.get("state") == "pending" else "waiting"
            }
        if not can_group(findings):
            return {"state": "skipped"}
        if stored.get("state") == "skipped":
            return {"state": "manual"}
        if stored.get("state") == "ready":
            if stored["signature"] == signature(findings):
                return {"state": "ready", "groups": stored["groups"]}
            return {"state": "manual", "message": "可核实的发现已变化，请重新归纳。"}
        return {
            "state": stored.get("state", "manual"),
            "message": stored.get("message", ""),
        }

    def recover(self):
        for row in self.db.all("grouping"):
            if row["state"] == "running":
                self._save(row["id"], "failed", message="上次归纳中断，请手动重试。")
            elif row["state"] == "pending":
                self.after_task(row["id"])

    def after_task(self, key):
        row = self.db.find("grouping", key)
        if row and row["state"] == "pending":
            self.start(key, automatic=True)

    def start(self, key, *, automatic=False):
        if key in self.jobs:
            return {"state": "running"}
        plan = self.db.find("plan", key)
        if not plan:
            raise Conflict("没有此计划")
        tasks = self.db.tasks(key)
        if not tasks or any(t["state"] not in FINAL for t in tasks):
            if automatic:
                return {"state": "pending"}
            raise Conflict("请等待本计划所有玩家结束后再归纳")
        for t in tasks:
            if t["state"] == "done" and t["report"]:
                t["report"] = validate_report(t, t["report"], self.db.root)
        findings = comparison(tasks)["findings"]
        status = self.status(key, tasks, findings)
        if status["state"] == "skipped":
            if automatic:
                self._save(key, "skipped")
            return status
        if status["state"] in ("running", "ready"):
            return status
        project = self.db.find("project", plan["project"])
        if not project or not allowed(project) or project != plan["build"]:
            message = "项目授权或版本与原计划不一致，未发送归纳请求。"
            self._save(key, "failed", message=message)
            return {"state": "failed", "message": message}
        self._save(key, "running")
        self.jobs[key] = asyncio.create_task(self._run(key, project, findings))
        return {"state": "running"}

    async def _run(self, key, project, findings):
        try:
            answer = await self.provider.group_findings(model_rows(findings), project)
            groups = checked_groups(answer, findings)
            self._save(key, "ready", signature=signature(findings), groups=groups)
        except asyncio.CancelledError:
            self._save(key, "failed", message="归纳中断，请手动重试。")
            raise
        except (Conflict, Unavailable) as exc:
            message = {
                "quota": "订阅额度不足，请恢复后重试。",
                "retry": "订阅服务暂不可用，请稍后重试。",
            }.get(getattr(exc, "cause", ""), str(exc))
            self._save(key, "failed", message=message)
        except (TypeError, ValueError):
            self._save(
                key, "failed", message="归纳结果未通过证据核验，已保留原始发现。"
            )
        except Exception:
            log.exception("群体归纳失败")
            self._save(key, "failed", message="未能完成归纳，已保留原始发现。")
        finally:
            self.jobs.pop(key, None)

    async def close(self):
        for job in self.jobs.values():
            job.cancel()
        await asyncio.gather(*self.jobs.values(), return_exceptions=True)
