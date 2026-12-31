"""Player decisions, personal memories and report evidence must stay distinct."""

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from unknownplayer.analysis import comparison, validate_report
from unknownplayer.api import create_app
from unknownplayer.gateway import Subscription
from unknownplayer.schema import TEMPLATES, Plan
from unknownplayer.store import Conflict, Store
from unknownplayer.worker import Worker


def plan(**options):
    return Plan(project="pilot", players=TEMPLATES[:1], title="试点", **options)


def test_blank_codex_model_never_copies_the_next_diagnostic(tmp_path, monkeypatch):
    db = Store(tmp_path)
    db.publish(plan(), "test")
    task = db.claim("one")
    task["call_model"] = "previous"

    async def cli(cmd, folder, input_data=b"", **kwargs):
        if "status" in cmd:
            return 0, "Logged in using ChatGPT"
        (Path(folder) / "answer.json").write_text("{}")
        return 0, "model:  \r\nunrelated diagnostic"

    monkeypatch.setattr("unknownplayer.gateway.executable", lambda: "codex")
    monkeypatch.setattr("unknownplayer.gateway.execute", cli)
    asyncio.run(
        Subscription(db).infer(
            "x", {}, project=task["build"], kind="decision", task=task
        )
    )
    assert task["call_model"] is None
    assert db.recent_audit("pilot")[0]["model"] is None


def test_policy_default_and_classic_are_frozen_in_each_plan(tmp_path):
    with TestClient(
        create_app(tmp_path, run=False),
        base_url="http://127.0.0.1",
        headers={"X-Workbench": "local"},
    ) as c:
        body = plan().model_dump(exclude={"id"})
        a = c.post("/v1/plans/new/publish", json=body)
        assert a.json().get("player_policy") == "feedback-v1"
        b = c.post("/v1/plans/old/publish", json={**body, "player_policy": "classic"})
        assert b.json()["player_policy"] == "classic"
        assert (
            c.post(
                "/v1/plans/new/publish", json={**body, "player_policy": "classic"}
            ).status_code
            == 409
        )
        assert (
            c.post(
                "/v1/plans/x/publish", json={**body, "player_policy": "other"}
            ).status_code
            == 422
        )
        assert {
            t["plan"]: t["player_policy"] for t in c.get("/v1/state").json()["tasks"]
        } == {"new": "feedback-v1", "old": "classic"}


def test_missing_policy_replays_old_request_and_stays_classic_on_resume(tmp_path):
    db = Store(tmp_path)
    request = plan(id="old")
    raw = request.model_dump(exclude={"id", "player_policy"})
    # An old saved plan has neither an explicit request parameter nor a strategy.
    base = db.publish(request, "old")
    parent = db.tasks("old")[0]
    parent.pop("player_policy", None)
    base.pop("player_policy", None)
    folder = tmp_path / "frames" / parent["id"]
    folder.mkdir(parents=True)
    for side in ("before", "after"):
        (folder / (side + ".png")).write_bytes(b"fixture")
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / (parent["id"] + ".json")).write_text(
        json.dumps({"origins": [{"origin": "http://localhost", "localStorage": []}]})
    )
    parent.update(
        state="done", events=[{"seq": 1, "before": "before.png", "after": "after.png"}]
    )
    with db.tx():
        db.put("task", parent)
        db.put("plan", base)
        db.put(
            "request",
            dict(
                id="old",
                ref="old",
                signature=json.dumps(
                    raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ),
            ),
        )
    assert db.publish(request, "old") == base
    child = db.publish(plan(source="old"), "next")
    assert child.get("player_policy") == "classic"
    assert db.tasks(child["id"])[0]["player_policy"] == "classic"
    assert db.tasks("old")[0] == parent


def task_with_history(tmp_path):
    db = Store(tmp_path)
    db.publish(plan(), "test")
    task = db.tasks()[0]
    task.update(
        state="done",
        prior_steps=3,
        prior_seconds=10,
        seconds=14,
        first_intent=2,
        report={"scores": [], "findings": []},
    )
    folder = tmp_path / "frames" / task["id"]
    folder.mkdir(parents=True)
    for seq in range(1, 5):
        event = dict(
            id=f"e{seq}",
            seq=seq,
            kind="click" if seq <= 3 else "wait",
            x=0.2,
            y=0.4,
            exit_intent=seq == 2,
            outcome="observed",
            before=f"{seq:04d}-before.png",
            after=f"{seq:04d}-after.png",
        )
        task["events"].append(event)
        for side in ("before", "after"):
            (folder / event[side]).write_bytes(b"fixture")
    return task


def test_segment_excludes_old_intentions_and_click_runs_but_preserves_lifetime(
    tmp_path,
):
    task = task_with_history(tmp_path)
    group = comparison([task])
    assert group["repetitions"] == []
    assert group["intentions"] == 0
    player = group["players"][0]
    assert (player["intent"], player["steps"], player["seconds"]) == (None, 1, 4)
    assert (player["lifetime_intent"], player["lifetime_steps"]) == (2, 4)
    task["events"][-1]["exit_intent"] = True
    assert comparison([task])["players"][0]["intent"] == 4
    task["events"][-1].update(kind="click", exit_intent=False)
    assert comparison([task])["repetitions"] == []


def test_old_frame_files_cannot_substantiate_new_findings(tmp_path):
    task = task_with_history(tmp_path)
    task["review"] = {
        "text": [1, 2, 4],
        "frames": [e[side] for e in task["events"] for side in ("before", "after")],
    }
    report = {
        "scores": [{"event": 1, "name": "核心玩法", "score": 4}],
        "findings": [{"event": 2}, {"event": 4}],
    }
    checked = validate_report(task, report, tmp_path)
    assert checked["findings"] == [{"event": 4}]
    assert checked["scores"] == []


def test_unreviewed_step_is_excluded_even_with_files_and_valid_sequence(tmp_path):
    task = task_with_history(tmp_path)
    task.update(
        prior_steps=0,
        mode="target",
        review={
            "text": [1, 2, 3],
            "frames": [
                "0001-before.png",
                "0001-after.png",
                "0002-after.png",
                "0004-before.png",
                "0004-after.png",
            ],
        },
    )
    result = validate_report(
        task,
        {
            "goal_met": True,
            "goal_event": 4,
            "scores": [dict(name="核心玩法", event=2, score=5)],
            "findings": [dict(event=i) for i in (1, 2, 3, 4)],
        },
        tmp_path,
    )
    assert not result["goal_met"] and result["scores"] == []
    assert result["findings"] == [{"event": 1}]
    assert result["missing"] == []
    assert result["reviewed"] == [1]
    assert (
        result["evidence"][1]["after_sent"] and not result["evidence"][1]["before_sent"]
    )
    assert not result["evidence"][3]["text_sent"]
    (tmp_path / "frames" / task["id"] / "0001-after.png").unlink()
    again = validate_report(task, result, tmp_path)
    assert again["missing"] == [1] and not again["findings"]


def test_report_uses_paired_frames_for_turning_points_and_records_actual_payload(
    tmp_path,
):
    db = Store(tmp_path)
    db.publish(plan(id="batch"), "batch")
    task = db.tasks()[0]
    task.update(phase="analysis", first_intent=15, finish="达到步数上限")
    folder = tmp_path / "frames" / task["id"]
    folder.mkdir(parents=True)
    for i in range(1, 64):
        e = dict(
            seq=i,
            id=f"e{i}",
            kind="click",
            x=0.1,
            y=0.2,
            exit_intent=i == 15,
            label="行动",
            observation="画面",
            outcome="observed",
            issue="无",
            before=f"{i:04d}-before.png",
            after=f"{i:04d}-after.png",
        )
        if i == 11:
            e["feedback"] = dict(
                event=10,
                event_id="e10",
                result="unmet",
                progress="same",
                evidence="仍在原地",
                private="仅限本地",
            )
        task["events"].append(e)
        for side in ("before", "after"):
            (folder / e[side]).write_bytes(b"image")
    with db.tx():
        db.put("task", task)

    class Capture(Subscription):
        async def infer(self, prompt, shape, images=(), **kwargs):
            self.payload = json.loads(prompt.split("\n")[-1])
            self.images = [p.name for p in images]
            return dict(findings=[dict(event=15), dict(event=17)], scores=[])

    model = Capture(db)
    asyncio.run(Worker(db, model).tick())
    saved = db.get(task["id"])
    assert saved["state"] == "done", saved["message"]
    assert len(model.images) == 12
    for seq in (10, 15):
        assert f"{seq:04d}-before.png" in model.images
        assert f"{seq:04d}-after.png" in model.images
    assert saved["review"]["frames"] == model.images
    seqs = [e["seq"] for e in model.payload["events"]]
    assert saved["review"]["text"] == seqs == sorted(set(seqs))
    assert 10 in seqs and 11 in seqs and 15 in seqs
    fb = next(e for e in model.payload["events"] if e["seq"] == 11)["feedback"]
    assert fb == {
        "event": 10,
        "result": "unmet",
        "progress": "same",
        "evidence": "仍在原地",
    }
    # Both turning points, both ends, and the widest gaps between them.
    assert model.payload["paired_events"] == [1, 10, 15, 39, 51, 63]
    assert saved["report"]["findings"] == [{"event": 15}]


def test_new_plan_cannot_change_continuation_policy(tmp_path):
    db = Store(tmp_path)
    db.publish(plan(id="base"), "base")
    t = db.tasks()[0]
    folder = tmp_path / "frames" / t["id"]
    folder.mkdir(parents=True)
    (folder / "a").touch()
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / (t["id"] + ".json")).write_text(
        '{"origins":[{"origin":"https://example.invalid","localStorage":[]}]}'
    )
    t.update(state="done", events=[dict(seq=1, before="a", after="a")])
    with db.tx():
        db.put("task", t)
    with pytest.raises(Conflict, match="策略"):
        db.publish(plan(source="base", player_policy="classic"), "wrong")


def test_recall_retains_relevant_and_unresolved_items_without_rotation(tmp_path):
    from unknownplayer.gateway import player_context

    db = Store(tmp_path)
    db.publish(plan(), "test")
    t = db.tasks()[0]
    snapshots = []
    for seq in range(1, 91):
        t["events"].append(
            dict(
                seq=seq,
                kind="click",
                scene="仓库" if seq >= 80 else "城镇",
                label="查看仓库",
                attempt=1,
                id=f"e{seq}",
            )
        )
        t["memory"].append(
            dict(
                event=seq,
                text="仓库的格子可扩展" if seq == 7 else f"风景{seq}",
                scene="仓库" if seq == 7 else "城外",
                status="goal" if seq == 3 else "supported",
                version=1,
            )
        )
        if seq in (84, 85, 90):
            snapshot = player_context(t)["memory"]
            snapshots.append({row["event"] for row in snapshot})
            assert {7, 3, seq} <= snapshots[-1]
            assert len(snapshot) <= 16
    assert len(snapshots[0] - snapshots[1]) <= 2
    t["player_policy"] = "classic"
    assert 3 not in {m["event"] for m in player_context(t)["memory"]}
    assert len(player_context(t)["memory"]) == 24


def test_pending_feedback_never_crosses_restore_skip_or_player_boundaries(tmp_path):
    from unknownplayer.gateway import player_context

    db = Store(tmp_path)
    db.publish(plan(), "a")
    t = db.tasks()[0]
    t.update(
        attempt=1,
        events=[
            dict(
                seq=1,
                id="e1",
                attempt=1,
                player="p0",
                outcome="observed",
                expected="看到三把钥匙",
                kind="click",
            )
        ],
    )
    assert player_context(t).get("previous", {}).get("event") == 1
    for override in [
        dict(prior_steps=1),
        dict(attempt=2),
        dict(skipped={"count": 1}),
        dict(stale=1),
        dict(player=TEMPLATES[1]),
    ]:
        assert player_context({**t, **override}).get("previous") is None
    assert "previous" not in player_context({**t, "player_policy": "classic"})


def test_segment_projection_and_export_limit_internal_data(tmp_path):
    t = task_with_history(tmp_path)
    t.update(
        review={"text": [4], "frames": ["0004-before.png", "0004-after.png"]},
        private_state="不得返回",
        call_model="internal",
        recall_stats={"3": {"count": 4}},
        interval_ms=3256,
        stale_ms=300,
        skipped_ms=500,
        skipped_count=1,
    )
    for e in t["events"]:
        e.update(
            label="旧段操作",
            observation="起始页",
            emotion="期待",
            diary="尝试",
            expected="进入",
            private_state="不得返回",
            timing_ms=dict(
                inference=100,
                execution=1000,
                settle=910,
                capture=8,
                readback=12,
                preflight=25,
                simulated=None,
            ),
        )
    t["events"][-1].update(
        label="本段操作",
        input_sent=False,
        forced_continue=True,
        requested_kind="stop",
        exit_intent=True,
    )
    db = Store(tmp_path)
    with db.tx():
        db.put("task", t)
    with TestClient(create_app(tmp_path, run=False), base_url="http://127.0.0.1") as c:
        res = c.get("/v1/reports/" + t["plan"])
        res.raise_for_status()
        assert "不得返回" not in res.text
        task = res.json()["tasks"][0]
        assert (
            not {"alias", "call_model", "pending", "review", "recall_stats"}
            & task.keys()
        )
        assert task["first_intent"] == 2
        stats = task["segment"]
        assert (
            stats["first_intent"] == 4 and stats["steps"] == 1 and stats["seconds"] == 4
        )
        assert stats["timing_ms"]["inference"] == 100
        assert stats["timing_ms"]["simulated"] is None
        assert stats["interval_ms"] == 3256 and stats["forced"] == 1
        assert task["events"][-1]["assessment"] == "unassessed_terminal"
        md = c.get("/v1/export/" + t["plan"]).text
        assert "旧段操作" not in md and "本段操作" in md
        for text in [
            "本段 1 步",
            "累计 4 步",
            "成对送审 1/1",
            "按约束继续",
            "终局未评估",
            "模型耗时",
        ]:
            assert text in md


def test_enhanced_prompt_excludes_clock_and_unrelated_data_and_carries_latest_feedback(
    tmp_path,
):
    from unknownplayer.schema import Action

    db = Store(tmp_path)
    db.publish(plan(), "sample")
    t = db.tasks()[0]
    t.update(
        attempt=1, question="不能给玩家的研究问题", report={"summary": "秘密研究结论"}
    )
    for seq in (1, 2):
        t["events"].append(
            dict(
                seq=seq,
                id=f"id{seq}",
                attempt=1,
                player="p0",
                kind="click",
                outcome="observed",
                label="打开",
                expected="看到提示",
            )
        )
    t["events"][-1]["feedback"] = dict(
        event=1, event_id="id1", result="unmet", evidence="还在门外", progress="same"
    )

    class Capture(Subscription):
        async def infer(self, prompt, shape, images=(), **kwargs):
            self.prompt = prompt
            self.context = json.loads(prompt.split("档案与记忆 ")[-1])
            self.fields = shape["properties"].keys()
            result = dict(
                kind="wait",
                x=0,
                y=0,
                end_x=0,
                end_y=0,
                label="看看",
                emotion="疑惑",
                expected="看到提示",
                issue="无",
                reason="好奇",
                diary="等等",
                observation="门",
                memory="",
                exit_intent=False,
            )
            if "prior_result" in self.fields:
                result.update(
                    prior_result="unknown",
                    prior_evidence="",
                    progress="unknown",
                    scene="入口",
                    memory_status="hypothesis",
                    memory_used=0,
                    memory_revises=0,
                )
            return result

    model = Capture(db)
    asyncio.run(model.decide(t, "frame.png"))
    for token in (
        "remaining_seconds",
        "elapsed_seconds",
        "不能给玩家",
        "秘密研究",
        "id1",
    ):
        assert token not in model.prompt
    assert model.context["previous"]["event"] == 2
    assert model.context["recent"][-1]["feedback"]["evidence"] == "还在门外"
    assert len(model.fields) > len(Action.model_fields)
    t.pop("player_policy")
    asyncio.run(model.decide(t, "frame.png"))
    assert "remaining_seconds" in model.context["clock"]
    assert (
        "previous" not in model.context
        and "feedback" not in model.context["recent"][-1]
    )
    assert set(model.fields) == set(Action.model_fields)


def test_recall_rejects_cross_player_and_missing_sources_before_resolving_revisions(
    tmp_path,
):
    from unknownplayer.player_state import recall

    db = Store(tmp_path)
    db.publish(plan(), "sample")
    t = db.tasks()[0]
    t.update(
        events=[
            dict(seq=i, player="p0" if i != 2 else "p1", id=f"e{i}")
            for i in range(1, 5)
        ],
        memory=[
            dict(event=1, text="合法回忆", source_id="e1"),
            dict(event=2, text="其他玩家", supersedes=1, source_id="e2"),
            dict(event=3, text="伪造修订", supersedes=1, source_id="bad"),
            dict(event=5, text="未来回忆", supersedes=1),
        ],
    )
    assert [row["text"] for row in recall(t)] == ["合法回忆"]


def test_new_report_without_review_manifest_does_not_fall_back_to_legacy(tmp_path):
    t = task_with_history(tmp_path)
    report = {
        "findings": [{"event": 4}],
        "scores": [],
        "goal_met": True,
        "goal_event": 4,
        "summary": "完成",
    }
    t.update(mode="target")
    invalid = validate_report(t, report, tmp_path)
    assert not invalid["findings"] and not invalid["goal_met"]
    assert (
        invalid["goal_event"] == 0
        and invalid["evidence"][0]["review_status"] == "omitted"
    )
    t.pop("player_policy")
    previous = validate_report(t, report, tmp_path)
    assert previous["findings"] and previous["goal_met"]
    assert previous["evidence"][0]["review_status"] == "legacy"


def test_unobserved_players_are_excluded_from_exit_denominator_and_stop_is_distinct(
    tmp_path,
):
    t = task_with_history(tmp_path)
    t["events"][-1].update(kind="stop", input_sent=False)
    other = {
        **t,
        "id": "none",
        "player": TEMPLATES[1],
        "events": [],
        "first_intent": None,
        "prior_steps": 0,
        "prior_seconds": 0,
        "seconds": 1,
        "skipped_count": 1,
    }
    group = comparison([t, other])
    assert group["count"] == 2
    assert group["observed"] == 1 and group["intentions"] == 0
    assert group["players"][0]["stopped"] and not group["players"][0]["abandoned"]
    assert group["players"][1]["steps"] == 0 and not group["players"][1]["stopped"]
    t["events"][-1].update(kind="abandon")
    changed = comparison([t, other])
    assert changed["intentions"] == 1 and changed["players"][0]["abandoned"]


def test_no_feedback_attribution_across_forced_steps_and_no_false_success(tmp_path):
    from unknownplayer.analysis import assessment, segment_stats

    t = task_with_history(tmp_path)
    t["events"][3].update(assessment="assessed", player="p0", forced_continue=True)
    t["events"].append(
        dict(
            seq=5,
            id="e5",
            kind="click",
            outcome="observed",
            player="p0",
            feedback=dict(
                event=4, event_id="e4", result="met", evidence="动画", progress="closer"
            ),
        )
    )
    assert assessment(t, 3) == "discontinuous"
    assert segment_stats(t)["feedback"]["assessed"] == 0
    t["events"][3]["forced_continue"] = False
    t["events"][4]["player"] = "p1"
    assert assessment(t, 3) == "discontinuous"
    t["events"][4]["player"] = "p0"
    assert assessment(t, 3) == "assessed"
    counts = segment_stats(t)["feedback"]
    assert counts["met"] == 1 and counts["unmet"] == 0 and counts["opportunities"] == 1
    assert assessment(t, 4) == "unassessed_terminal"


def test_same_scene_and_same_actions_extra_model_latency_cannot_change_player_context(
    tmp_path,
):
    from unknownplayer.gateway import player_context

    db = Store(tmp_path)
    db.publish(plan(), "time")
    t = db.tasks()[0]
    t.update(
        attempt=1,
        seconds=5,
        events=[
            dict(
                seq=1,
                player="p0",
                id="e1",
                attempt=1,
                kind="click",
                outcome="observed",
                expected="看提示",
                timing_ms={"inference": 4500},
            )
        ],
        memory=[dict(event=1, source_id="e1", text="仓库在右下方")],
    )
    ctx = player_context(t)
    t["seconds"] += 100
    t["events"][0]["timing_ms"]["inference"] += 100000
    slow = player_context(t)
    for row in (ctx, slow):
        row["clock"].pop("remaining_seconds", None)
        row["clock"].pop("elapsed_seconds", None)
    assert ctx == slow
    assert not t.get("recall_stats")


def test_full_run_review_spreads_pairs_when_one_early_issue_repeats(tmp_path):
    from unknownplayer.analysis import review_plan

    t = task_with_history(tmp_path)
    t.update(prior_steps=0)
    folder = tmp_path / "frames" / t["id"]
    for i in range(5, 21):
        e = dict(
            seq=i,
            id=f"e{i}",
            kind="click",
            outcome="observed",
            before=f"{i:04d}-before.png",
            after=f"{i:04d}-after.png",
        )
        for side in ("before", "after"):
            (folder / e[side]).touch()
        t["events"].append(e)
    t["events"][1]["exit_intent"] = False
    for i in (4, 5):
        t["events"][i - 1].update(
            issue="游戏阻碍",
            feedback=dict(
                event=i - 1, event_id=f"e{i - 1}", result="unmet", progress="same"
            ),
        )
    review = review_plan(t, folder)
    assert len(review["frames"]) == 5
    for i in (3, 20):
        assert all(
            f"{i:04d}-{side}.png" in review["frames"] for side in ("before", "after")
        )
    assert "0004-after.png" in review["frames"] and {3, 4, 20} <= set(review["text"])
    assert t.get("review") is None


def test_inherited_last_step_never_shows_as_awaiting_feedback(tmp_path):
    from unknownplayer.analysis import assessment

    t = task_with_history(tmp_path)
    t.update(state="running", events=t["events"][:3])
    assert assessment(t, 2) == "unassessed_terminal"


def test_stale_retry_tells_player_input_was_not_sent_without_creating_a_memory(
    tmp_path,
):
    from unknownplayer.gateway import player_context

    db = Store(tmp_path)
    db.publish(plan(), "fresh")
    task = db.tasks()[0]
    assert "unsent_changes" not in player_context(task)
    task.update(stale=2, stale_count=6)
    ctx = player_context(task)
    assert ctx.get("unsent_changes") == 2
    assert ctx["previous"] is None and not ctx["memory"] and not ctx["recent"]
    assert "unsent_changes" not in player_context({**task, "player_policy": "classic"})
    assert "unsent_changes" not in player_context({**task, "stale": 0})


def test_no_basis_never_promotes_a_guess_or_rewrites_an_invisible_memory(tmp_path):
    from unknownplayer.player_state import apply_observation, recall
    from unknownplayer.schema import FeedbackDecision

    db = Store(tmp_path)
    db.publish(plan(), "sample")
    t = db.tasks()[0]
    t.update(
        attempt=1,
        events=[
            dict(
                seq=1,
                id="s1",
                player="p0",
                attempt=1,
                kind="click",
                outcome="observed",
                changed=True,
                expected="进门",
            )
        ],
        memory=[dict(event=1, source_id="s1", text="门上有锁", status="hypothesis")],
    )
    current = dict(
        seq=2, id="s2", player="p0", attempt=1, kind="wait", outcome="observed"
    )
    a = FeedbackDecision(
        kind="wait",
        x=0,
        y=0,
        end_x=0,
        end_y=0,
        label="等一下",
        emotion="困惑",
        observation="背景变化",
        expected="进门",
        issue="无",
        reason="等等看",
        diary="没看清",
        exit_intent=False,
        scene="城门",
        prior_result="met",
        prior_evidence=" ",
        progress="closer",
        memory="好像开门了",
        memory_status="supported",
        memory_used=77,
        memory_revises=77,
    )
    apply_observation(t, a, current)
    assert current["feedback"]["result"] == current["feedback"]["progress"] == "unknown"
    assert "memory_used" not in current and not t.get("recall_stats")
    assert (
        t["memory"][-1]["status"] == "hypothesis"
        and t["memory"][-1]["supersedes"] is None
    )
    t["events"].append(current)
    assert [item["event"] for item in recall(t)] == [1, 2]


def test_report_hears_every_complaint_and_knows_what_the_player_missed(tmp_path):
    from unknownplayer.analysis import complaints, review_plan
    from unknownplayer.gateway import unseen_seconds

    t = task_with_history(tmp_path)
    t.update(prior_steps=0)
    folder = tmp_path / "frames" / t["id"]
    t["events"] = []
    for i in range(1, 61):
        e = dict(
            seq=i,
            id=f"e{i}",
            kind="click",
            outcome="observed",
            time=1000 + i * 14 + (165 if i >= 40 else 0),
            timing_ms=dict(inference=11000, execution=1000, simulated=None),
            before=f"{i:04d}-before.png",
            after=f"{i:04d}-after.png",
            bother="引导太长" if i in (19, 26, 33) else "",
        )
        for side in ("before", "after"):
            (folder / e[side]).touch()
        t["events"].append(e)
    review = review_plan(t, folder)
    assert len(review["frames"]) == 12 and len(review["text"]) == 60
    steps = sorted({int(name[:4]) for name in review["frames"]})
    assert {1, 19, 60} <= set(steps)
    assert max(b - a for a, b in zip(steps, steps[1:])) <= 21
    assert [c["event"] for c in complaints(t)] == [19, 26, 33]
    # Only a long loss counts, not the usual wait for the model.
    late = [e["seq"] for e in t["events"] if unseen_seconds(t, e)]
    assert late == [40] and unseen_seconds(t, t["events"][39]) == 167
    # Waiting for a tap to settle is already part of executing it.
    e = t["events"][39]
    e["timing_ms"].update(execution=1900, settle=1800, readback=100)
    e["time"] = t["events"][38]["time"] + 13 + 20
    assert unseen_seconds(t, e) == 20
    # An older record without these fields still gets a report.
    for e in t["events"]:
        del e["bother"], e["timing_ms"], e["time"]
    assert complaints(t) == [] and not unseen_seconds(t, t["events"][39])
