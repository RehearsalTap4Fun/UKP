import json

import pytest

from unknownplayer.gateway import player_context
from unknownplayer.schema import TEMPLATES, Plan
from unknownplayer.store import Conflict, Store
from unknownplayer.worker import Worker


def setup(tmp):
    db = Store(tmp)
    p = db.publish(
        Plan(
            id="base",
            project="pilot",
            title="首轮",
            players=TEMPLATES[:2],
            steps=1,
            minutes=1,
        ),
        "base",
    )
    sessions = tmp / "sessions"
    sessions.mkdir()
    for t in db.tasks():
        folder = tmp / "frames" / t["id"]
        folder.mkdir(parents=True)
        for s in ["before", "after"]:
            (folder / f"0001-{s}.png").write_bytes(t["id"].encode())
        (sessions / (t["id"] + ".json")).write_text(
            json.dumps(
                {
                    "origins": [
                        {
                            "origin": "https://example.invalid",
                            "localStorage": [{"name": "name", "value": t["alias"]}],
                        }
                    ]
                }
            )
        )
        t.update(
            state="done",
            finish="达到步数上限",
            phase="analysis",
            seconds=11.5,
            attempt=1,
            memory=[dict(text="我的英雄", event=1)],
            report={"summary": "旧报告"},
            events=[
                dict(
                    id=t["id"],
                    seq=1,
                    label="初见",
                    kind="nickname",
                    before="0001-before.png",
                    after="0001-after.png",
                    elapsed=11.5,
                )
            ],
        )
        with db.tx():
            db.put("task", t)
    return db, Plan(
        id="next",
        project="pilot",
        title="续玩",
        players=p["players"],
        source="base",
        depth="策略探索",
        question="只给分析师",
    )


def test_follow_up_preserves_independent_snapshots(tmp_path):
    db, p = setup(tmp_path)
    originals = db.tasks("base")
    assert p.steps is None and p.minutes is None
    assert db.publish(p, "next") == db.publish(p, "next")
    assert db.tasks("base") == originals
    assert len(db.tasks("next")) == 2
    for original, t in zip(originals, db.tasks("next")):
        assert t["max_steps"] is None and t["minutes"] == original["player"]["session"]
        assert t["seconds"] == t["prior_seconds"] == 11.5 and t["prior_steps"] == 1
        assert (
            t["alias"] == original["alias"]
            and t["events"] == original["events"]
            and t["memory"] == original["memory"]
        )
        assert (
            t["id"] != original["id"]
            and t["phase"] == "play"
            and t["state"] == "queued"
            and not t["report"]
        )
        assert (tmp_path / "sessions" / (t["id"] + ".json")).read_bytes() == (
            tmp_path / "sessions" / (original["id"] + ".json")
        ).read_bytes()
        assert (
            tmp_path / "frames" / t["id"] / "0001-after.png"
        ).read_bytes() == original["id"].encode()
        assert "只给分析师" not in str(player_context(t))
    with pytest.raises(Conflict):
        db.publish(p.model_copy(update={"id": "next2"}), "next2")


def test_cannot_mix_missing_or_mismatched_saves(tmp_path):
    db, p = setup(tmp_path)
    wrong = p.model_copy(deep=True)
    wrong.players[1].name = "冒名"
    with pytest.raises(Conflict):
        db.publish(wrong, "next")
    t = db.tasks()[-1]
    (tmp_path / "sessions" / (t["id"] + ".json")).unlink()
    with pytest.raises(Conflict):
        db.publish(p, "next")
    assert not db.tasks("next")
    assert not db.find("plan", "next")


def test_deadline_does_not_stop_at_twenty_or_repeat_input():
    t = {"minutes": 12, "seconds": 305, "max_steps": None, "prior_steps": 20}
    assert Worker.finish_reason(t, "click", 21) is None
    assert Worker.finish_reason(t, "stop", 21) is None
    t["seconds"] = 720
    assert Worker.finish_reason(t, "click", 74) == "达到计划时长"
    assert (
        Worker.finish_reason({**t, "seconds": 6, "max_steps": 1}, "click", 1)
        == "达到步数上限"
    )
