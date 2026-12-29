import time

import pytest

from unknownplayer.analysis import comparison, discovery
from unknownplayer.gateway import classify, player_context
from unknownplayer.schema import TEMPLATES, Action, Plan, Project
from unknownplayer.store import Conflict, Store
from unknownplayer.worker import Worker


def make(db, **kw):
    data = dict(
        title="体验",
        players=TEMPLATES[:2],
        steps=8,
        project="pilot",
        question="隐藏假设",
    )
    plan = db.publish(Plan(**{**data, **kw}), "publish-1")
    return db.tasks(plan["id"])


def test_isolation_freeze_and_idempotence(tmp_path):
    db = Store(tmp_path)
    tasks = make(db)
    assert len(tasks) == 2 and {t["id"] for t in tasks} == {t["id"] for t in make(db)}
    assert tasks[0]["player"]["name"] != tasks[1]["player"]["name"]
    with pytest.raises(Conflict):
        make(db, steps=10)
    assert "隐藏假设" not in str(player_context(tasks[0]))
    assert "http" not in str(player_context(tasks[0]))
    assert "隐藏假设" not in str(player_context(tasks[1]))
    assert Store(tmp_path).tasks(tasks[0]["plan"]) == tasks


@pytest.mark.parametrize(
    "settings, minutes, steps",
    [
        ({"steps": None}, 12, None),
        ({"minutes": 24, "steps": 5}, 12, 5),
        ({"minutes": 3, "steps": None}, 3, None),
        ({"unlimited_time": True, "steps": 5}, None, 5),
        ({"unlimited_time": True, "steps": None}, None, None),
    ],
)
def test_independent_play_limits(tmp_path, settings, minutes, steps):
    db = Store(tmp_path)
    t = make(db, **settings)[0]
    assert (t["minutes"], t["max_steps"]) == (minutes, steps)
    assert Worker.finish_reason(t, "click", 5) == ("达到步数上限" if steps else None)
    t["seconds"] = 720
    assert Worker.finish_reason(t, "click", 1) == ("达到计划时长" if minutes else None)
    context = player_context(t)
    assert context["clock"]["can_end_early"] is True
    assert context["clock"]["remaining_seconds"] == (0 if minutes else None)
    if minutes is None:
        assert "session" not in context["persona"]
        assert t["player"]["session"] == 12
    assert Worker.finish_reason(t, "stop", 1) == "玩家主动结束"


@pytest.mark.parametrize("extra", [{"minutes": 5}, {"source": "previous"}])
def test_unlimited_time_rejects_conflicting_plans(extra):
    with pytest.raises(ValueError):
        Plan(
            title="冲突设置",
            project="pilot",
            players=TEMPLATES[:1],
            unlimited_time=True,
            **extra,
        )


def test_exclusive_lease_and_control(tmp_path):
    db = Store(tmp_path)
    first, second = make(db)
    t = db.claim("pc")
    assert t["id"] == first["id"]
    assert db.claim("pc") is None
    db.control(t["id"], "pause")
    assert not db.valid(t)
    db.release(t)
    assert db.get(t["id"])["state"] == "paused"
    assert db.claim("pc")["id"] == second["id"]
    db.control(t["id"], "resume")
    assert not db.valid(t)
    with pytest.raises(Conflict):
        db.save(t)
    db.control(t["id"], "cancel")
    with pytest.raises(Conflict):
        db.control(t["id"], "resume")


def test_quota_never_overrides_manual_pause(tmp_path):
    db = Store(tmp_path)
    make(db)
    one = db.claim("pc")
    db.suspend(one, "quota", "等待", 15)
    db.control(one["id"], "pause")
    db.wake(time.time() + 90)
    assert db.get(one["id"])["state"] == "paused"
    assert db.claim("pc")["id"] != one["id"]


def test_project_cannot_send_when_restricted(tmp_path):
    db = Store(tmp_path)
    make(db)
    t = db.claim("pc")
    project = Project(**db.projects()[0])
    project.policy = "private"
    db.set_project(project)
    assert not db.valid(t)
    assert db.claim("other") is None
    assert db.get(t["id"])["state"] == "blocked"


def test_modes_and_validation(tmp_path):
    with pytest.raises(ValueError):
        Plan(players=[TEMPLATES[0]] * 2, title="a", project="pilot")
    with pytest.raises(ValueError):
        Project(name="test", url="file:///local", version="1")
    with pytest.raises(ValueError):
        Action(kind="click", x=1.1, y=0.5)
    assert classify("usage_limit_reached") == "quota"
    assert classify("temporarily rate limited") == "retry"
    assert classify("invalid authentication token") == "auth"
    assert classify("Unknown model") == "blocked"


def test_deduplicate_missing_and_counterexamples():
    rows = [
        {
            "id": str(i),
            "mode": "natural",
            "start": 1,
            "seconds": 91,
            "found": 15 if i < 3 else None,
            "reason": "complete",
        }
        for i in range(12)
    ]
    rows[10]["start"] = rows[11]["start"] = None
    rows[9].update(seconds=10, reason="disconnect")
    assert discovery(rows + [rows[1], dict(rows[0], id="goal", mode="target")]) == (
        3,
        9,
        4,
    )
    assert discovery([{**rows[0], "start": None}]) == (0, 0, 1)
    assert discovery([dict(rows[2], found=92)]) == (0, 1, 0)
    assert discovery([dict(rows[8], seconds=4, reason="abandon")]) == (0, 1, 0)


def test_inflight_ack_survives_a_pause_request(tmp_path):
    db = Store(tmp_path)
    make(db)
    row = db.claim("pc")
    row["pending"] = {"id": "a1", "label": "输入昵称"}
    db.save(row)
    db.control(row["id"], "pause")
    row["events"].append({"seq": 1, "id": "a1"})
    row["pending"] = None
    db.receipt(row, "a1")
    db.release(row)
    saved = db.get(row["id"])
    assert saved["state"] == "paused" and saved["pending"] is None
    assert len(saved["events"]) == 1
    with pytest.raises(Conflict):
        db.receipt(row, "a1")


def test_repeated_targets_are_visible_to_player_and_reviewer(tmp_path):
    first, other = make(Store(tmp_path))
    for task in (first, other):
        task.update(state="done", report={"scores": [], "findings": []})
    first["events"] = [
        dict(seq=n, x=x, y=0.5, kind="click", label="触碰", changed=True)
        for n, x in enumerate([0.2, 0.21, 0.19, 0.7], 1)
    ]
    assert player_context(first)["recent"][0]["x"] == 0.2
    comparisons = comparison([first, other])
    assert comparisons["repetitions"] == [
        dict(task=first["id"], player=first["player"]["name"], start=1, end=3)
    ]
    assert comparisons["count"] == 2
