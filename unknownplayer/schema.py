"""Versioned inputs shared by the workbench and execution adapters."""

from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


def uid():
    return uuid4().hex[:16]


class Record(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, allow_inf_nan=False
    )


Name = Annotated[str, Field(min_length=1, max_length=48)]
Identity = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,40}$")]
Text = Annotated[str, Field(max_length=600)]
Point = Annotated[float, Field(ge=0, le=1)]
Box = tuple[Point, Point, Point, Point]


class Project(Record):
    id: Identity = Field(default_factory=uid)
    name: Name
    url: str = Field(max_length=1024)
    version: Name
    policy: Literal["public", "internal", "private"] = "private"
    masks: list[Box] = Field(default_factory=list, max_length=12)
    width: int = Field(440, ge=320, le=1440)
    height: int = Field(820, ge=360, le=1000)
    safe: bool = False
    revision: int = 0

    @model_validator(mode="after")
    def validate_entry(self):
        u = urlsplit(self.url)
        if (
            u.scheme not in {"http", "https"}
            or not u.hostname
            or u.username is not None
            or u.password is not None
            or "\\" in self.url
            or u.query
            or u.fragment
        ):
            raise ValueError("使用不带凭据、查询参数或片段的 HTTP(S) 游戏地址")
        if u.port == 0 or any(c.isspace() for c in self.url):
            raise ValueError("游戏地址无效")
        if any(x >= r or y >= b for x, y, r, b in self.masks):
            raise ValueError("遮罩右下角必须在左上角之后")
        if self.policy == "internal" and not self.masks:
            raise ValueError("内部项目须指定画面遮罩")
        return self


class Persona(Record):
    project: Identity = "pilot"
    id: Identity = Field(default_factory=uid)
    name: Name
    archetype: Name
    avatar: int = Field(0, ge=0, le=5)
    motivation: Text
    experience: Text = "首次接触"
    patience: int = Field(50, ge=0, le=100)
    strategy: int = Field(50, ge=0, le=100)
    reading: int = Field(50, ge=0, le=100)
    spend: int = Field(0, ge=0, le=1000000)
    style: Text = ""
    session: int = Field(15, ge=1, le=240)
    version: int = 1

    @model_validator(mode="after")
    def check(self):
        if self.spend and "零氪" in self.archetype + self.style:
            raise ValueError("零氪档案的模拟月预算应为零")
        return self


def template(i, name, kind, goal, xp, p, s, r, c, m):
    return Persona(
        id=f"p{i}",
        name=name,
        archetype=kind,
        avatar=i,
        motivation=goal,
        experience=xp,
        patience=p,
        strategy=s,
        reading=r,
        spend=c,
        session=m,
    ).model_dump()


TEMPLATES = [
    template(
        0,
        "小满",
        "游戏新手",
        "弄懂眼前的目标，偏爱直观提示，不熟悉数值术语。",
        "第一次接触同类玩法",
        50,
        18,
        70,
        0,
        12,
    ),
    template(
        1,
        "阿岚",
        "策略玩家",
        "通过对照不同策略找到更好的资源分配方式。",
        "熟悉战术和资源规划",
        85,
        96,
        90,
        200,
        40,
    ),
    template(
        2,
        "栗子",
        "休闲玩家",
        "碎片时间随手体验，需要轻松、有趣和及时反馈。",
        "偶尔玩休闲手游",
        30,
        30,
        25,
        30,
        8,
    ),
    template(
        3,
        "青禾",
        "美术偏好",
        "喜欢细看角色、配色、动作与场景，容易被美术细节吸引。",
        "接触过多类独立游戏",
        70,
        45,
        58,
        80,
        25,
    ),
    template(
        4,
        "老周",
        "资深玩家",
        "关注机制新意、成长节奏和重复劳动，喜欢自主探索。",
        "八年游戏经历",
        65,
        80,
        40,
        500,
        30,
    ),
]


MAX_PLAYERS = 24


class ExecutionSettings(Record):
    max_parallel: int = Field(5, strict=True, ge=1, le=MAX_PLAYERS)
    limited_vision_enabled: bool = Field(True, strict=True)
    # Which signed-in CLI this computer uses. A task keeps the one it was published with.
    provider: Literal["codex", "claude"] = "codex"
    # Claude only, in the CLI's own API-price estimate. None means no limit.
    budget_usd: float | None = Field(None, gt=0, le=1000)

    @model_validator(mode="after")
    def check(self):
        if not self.model_fields_set:
            raise ValueError("没有要保存的设置")
        return self


class Plan(Record):
    id: Identity = Field(default_factory=uid)
    project: Identity
    title: Name
    players: list[Persona] = Field(min_length=1, max_length=MAX_PLAYERS)
    mode: Literal["natural", "target"] = "natural"
    goal: Text = ""
    question: Text = ""
    depth: Literal["初见", "完整循环", "策略探索", "长期体验"] = "初见"
    source: Identity | None = None
    # Omission preserves existing idempotency keys. Resolve once at publication.
    player_policy: Literal["classic", "feedback-v1"] | None = Field(
        None, exclude_if=lambda value: value is None
    )
    vision_policy: Literal["full", "limited-v1", "limited-v2"] | None = Field(
        None, exclude_if=lambda value: value is None
    )
    # Rhythm and attitude to guides taken from people's records. Omission keeps the old.
    habits: Literal["observed-v1"] | None = Field(
        None, exclude_if=lambda value: value is None
    )
    # An explicit False on a limited plan selects the research control without look.
    allow_look: bool | None = Field(None, strict=True, exclude_if=lambda v: v is None)
    # Which paired device plays. "any" takes whichever is free, omission means this computer.
    device: Identity | None = Field(None, exclude_if=lambda value: value is None)
    steps: int | None = Field(None, ge=1, le=500)
    minutes: int | None = Field(None, ge=1, le=240)
    # Omit the default to preserve existing publish request signatures.
    unlimited_time: bool = Field(False, exclude_if=lambda value: not value)
    project_revision: int | None = None

    @model_validator(mode="after")
    def check(self):
        if self.allow_look and (
            self.vision_policy == "full" or (not self.source and not self.vision_policy)
        ):
            raise ValueError("仅有限视野可以主动再看")
        if self.unlimited_time and self.minutes is not None:
            raise ValueError("时间不限时不能同时指定分钟数")
        if self.source and (
            self.mode != "natural"
            or self.steps is not None
            or self.minutes is not None
            or self.unlimited_time
        ):
            raise ValueError("沿用存档时按原档案时长自然游玩，不限制步数")
        if self.mode == "target" and not self.goal:
            raise ValueError("指定目标模式需要填写目标")
        if len({p.id for p in self.players}) != len(self.players):
            raise ValueError("同一玩家不能重复加入计划")
        return self


def can_end_early(task):
    return not task.get("prior_steps") and (
        task["mode"] == "natural"
        or (task["minutes"] is None and task["max_steps"] is None)
    )


class Action(Record):
    kind: Literal[
        "click",
        "drag",
        "scroll",
        "nickname",
        "wait",
        "stop",
        "abandon",
        "complete",
        "look",
    ]
    x: Point
    y: Point
    end_x: Point
    end_y: Point
    label: Name
    observation: Text
    reason: Text
    expected: Text
    emotion: Name
    memory: Text
    exit_intent: bool
    issue: Literal["无", "游戏阻碍", "识别存疑", "执行异常", "暂无法判断"]
    last_result: Literal["无", "有效果", "没反应", "不确定"] = "无"
    gain: Literal["无", "小进展", "大进展"] = "无"
    # What feels tedious right now, in a few words. Empty when nothing does.
    bother: Text = ""
    diary: Text


class FeedbackDecision(Action):
    """One inference covers the previous observation and the next action."""

    scene: Name
    prior_result: Literal["met", "unmet", "unknown"]
    prior_evidence: Text
    progress: Literal["closer", "setback", "same", "unknown"]
    memory_status: Literal["hypothesis", "supported", "questioned", "goal"]
    memory_revises: int = Field(ge=0, strict=True)
    memory_used: int = Field(ge=0, strict=True)


class VisualFeedbackDecision(FeedbackDecision):
    """A location supporting the previous result, independent of the next action."""

    evidence_x: Point
    evidence_y: Point


DIMENSIONS = [
    "核心玩法",
    "策略深度",
    "玩法创新",
    "美术表现",
    "视听体验",
    "沉浸体验",
    "交互体验",
    "新手体验",
    "成长体验",
    "数值体验",
    "商业化体验",
    "社交体验",
    "长线体验",
    "情绪体验",
    "技术体验",
]
