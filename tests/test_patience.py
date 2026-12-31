import asyncio
import time

import pytest
from test_runtime import Fake, page_server, start

from unknownplayer.patience import budget, ledger, replay
from unknownplayer.worker import Worker


def step(seq, **kw):
    return {
        **dict(seq=seq, kind="click", changed=True, played=5, issue="无"),
        **dict(last_result="有效果", gain="无"),
        **kw,
    }


def points(rows):
    return [[c["points"] for c in row["changes"]] for row in rows]


def test_time_costs_one_point_every_fifteen_seconds():
    rows, leave = replay([step(i) for i in range(1, 8)], 12)
    assert points(rows) == [[], [], [-1], [], [], [-1], []]
    assert leave is None and rows[-1]["left"] == 10


def test_short_steps_are_charged_when_they_reach_fifteen_seconds():
    # 150 float additions of 0.1 stop just short of 15.
    rows, _ = replay([step(i, played=0.1) for i in range(1, 151)], 12)
    assert points(rows)[-1] == [-1] and not any(points(rows)[:-1])


def test_no_response_escalates_and_blockage_is_charged_once():
    events = [
        step(1, played=0),
        step(2, played=0, last_result="没反应"),
        step(3, played=0, last_result="没反应", issue="游戏阻碍"),
        step(4, played=0, issue="游戏阻碍"),
        step(5, played=0, last_result="没反应"),
    ]
    assert points(replay(events, 12)[0]) == [[], [-1], [-2, -2], [], [-1]]


def test_pixels_settle_only_what_the_player_left_open():
    def cost(**kw):
        return points(replay([step(1, played=0, **kw), after], 12)[0])[1]

    after = step(2, played=0, last_result="不确定")
    assert cost(changed=False) == [-1]
    assert cost(changed=True) == []
    assert cost(changed=False, kind="wait") == []
    after = step(2, played=0)
    assert cost(changed=False) == []


def test_gains_are_capped_and_patience_does_not_revive():
    rows, leave = replay([step(1, played=0, gain="大进展")], 12)
    assert rows[0]["left"] == 12 and leave is None
    events = [step(1, played=30), step(2, played=0, gain="大进展")]
    rows, leave = replay(events, 2)
    assert leave == 1 and [row["left"] for row in rows] == [0, 0]


def test_complaints_cost_patience_once_until_they_come_back():
    said = ["", "引导太长", "还在引导", "", "引导又来了"]
    events = [step(i, played=0, bother=x) for i, x in enumerate(said, 1)]
    rows, _ = replay(events, 12)
    assert points(rows) == [[], [-1], [], [], [-1]]
    assert rows[1]["changes"][0]["reason"] == "觉得烦：引导太长"


def test_a_complaint_on_an_unsettled_look_still_counts():
    first = step(1, id="a", played=0, input_sent=True, vision={"file": "x"})
    look = step(2, played=0, kind="look", vision={"file": "x"}, bother="步骤太多")
    rows, _ = replay([first, look], 12)
    assert rows[1]["changes"] == [{"points": -1, "reason": "觉得烦：步骤太多"}]


def test_one_reward_over_several_screens_counts_once():
    gains = ["大进展", "大进展", "小进展", "无", "大进展"]
    events = [step(i, played=0, gain=x) for i, x in enumerate(gains, 1)]
    assert points(replay(events, 12)[0]) == [[3], [], [1], [], [3]]


@pytest.mark.parametrize("looks", [0, 1, 2])
@pytest.mark.parametrize(
    "judgment, expected",
    [
        ({"gain": "大进展"}, [3]),
        ({"gain": "小进展"}, [1]),
        ({"issue": "游戏阻碍"}, [-2]),
        ({"issue": "游戏阻碍", "last_result": "没反应"}, [-1, -2]),
    ],
)
def test_first_settlement_credits_the_input_even_on_a_look(looks, judgment, expected):
    def event(seq, kind, **fields):
        return step(
            seq,
            id=f"e{seq}",
            kind=kind,
            input_sent=kind == "click",
            player="p",
            attempt=1,
            vision={"file": "view.png"},
            played=0,
            **fields,
        )

    events = [event(1, "click")]
    if looks == 2:
        events.append(event(2, "look", last_result="不确定"))
    events.append(
        event(
            len(events) + 1, "look" if looks else "wait", response_to="e1", **judgment
        )
    )
    events.append(event(len(events) + 1, "look", response_to="e1", **judgment))
    rows, _ = replay(events, 12)
    assert points(rows) == [[]] * max(1, looks) + [expected, []]


@pytest.mark.parametrize(
    "first,second",
    [("look", "wait"), ("wait", "look"), ("wait", "wait"), ("look", "look")],
)
@pytest.mark.parametrize(
    "earlier,later,expected",
    [
        ("小进展", "无", [[1], []]),
        ("小进展", "小进展", [[1], []]),
        ("小进展", "大进展", [[1], [2]]),
        ("大进展", "小进展", [[3], []]),
    ],
)
def test_unsettled_gain_credits_only_the_increase_for_one_input(
    tmp_path, first, second, earlier, later, expected
):
    from test_vision_runtime import response, run

    initial = response(first, "不确定", gain=earlier).model_copy(
        update={"prior_evidence": "看到奖励"}
    )
    final = response(second, "有效果", gain=later).model_copy(
        update={"prior_result": "met", "prior_evidence": "确认奖励"}
    )
    task, _, _ = run(
        tmp_path, [response("click", "无"), initial, final, response("stop", "无")]
    )
    assert task["state"] == "done", task["message"]
    original, early, late, _ = task["events"]
    assert early["feedback"]["result"] == "unknown" and "response_to" not in early
    assert late["response_to"] == original["id"]
    assert [early["gain"], late["gain"]] == [earlier, later]
    assert points(ledger(task)["steps"]) == [[], *expected, []]


def test_gain_follows_the_previous_input_even_when_the_reply_sends_another(tmp_path):
    from test_vision_runtime import response, run

    task, _, _ = run(
        tmp_path,
        [
            response("click", "无"),
            response("wait", "不确定", gain="小进展"),
            response("click", "有效果", gain="大进展"),
            response("stop", "有效果", gain="大进展"),
        ],
    )
    first, _, another, last = task["events"]
    assert (
        another["response_to"] == first["id"] and last["response_to"] == another["id"]
    )
    assert points(ledger(task)["steps"]) == [[], [1], [2], [3]]
    # Old releases keep their consecutive-screen discount.
    assert points(ledger({**task, "feedback_source": None})["steps"]) == [
        [],
        [1],
        [3],
        [],
    ]
    # A malformed or foreign reference cannot claim an earlier gain.
    task["events"][1]["feedback"]["event_id"] = "elsewhere"
    assert points(ledger(task)["steps"]) == [[], [], [3], [3]]


def test_feedback_gain_keeps_prior_deduction_order_and_patience_cap(tmp_path):
    from test_vision_runtime import response, run

    task, _, _ = run(
        tmp_path,
        [
            response("click", "无"),
            response("look", "没反应", gain="小进展", issue="游戏阻碍"),
            response("stop", "无"),
        ],
    )
    result = ledger(task)
    assert points(result["steps"]) == [[], [-1, -2, 1], []]
    assert result["left"] == result["max"] - 2
    # Programmatic estimates for all patience profiles use the same gain rule.
    assert result["others"] == ledger({**task, "feedback_source": None})["others"]


def test_ledger_compares_types_and_restarts_on_continuation():
    assert [budget(x) for x in (0, 50, 100)] == [4, 12, 20]
    task = dict(
        player=dict(patience=50),
        events=[step(i, played=15) for i in range(1, 16)],
    )
    row = ledger(task)
    assert row["leave"] == 12 and row["left"] == 0
    assert [x["leave"] for x in row["others"]] == [7, 12, None]
    row = ledger({**task, "prior_steps": 13})
    assert row["left"] == 10 and [x["seq"] for x in row["steps"]] == [14, 15]


def test_old_records_without_new_fields_still_work():
    old = [dict(seq=i, kind="click", changed=False, issue="无") for i in (1, 2)]
    assert ledger(dict(player=dict(patience=50), events=old))["left"] == 11
    empty = ledger(dict(player=dict(patience=50), events=[]))
    assert empty["left"] == empty["max"] == 12


def test_model_thinking_is_not_play_time(tmp_path):
    class Slow(Fake):
        async def decide(self, task, image):
            await asyncio.sleep(6)
            return await super().decide(task, image)

    async def case(url):
        db, plan = start(tmp_path, url)
        began = time.monotonic()
        await Worker(db, Slow()).tick()
        total = time.monotonic() - began
        t = db.tasks(plan["id"])[0]
        event = t["events"][0]
        assert t["seconds"] == event["played"] == event["elapsed"]
        assert 6 < t["wall"] < total
        # Three seconds are counted instead of the six the model took.
        assert t["wall"] - t["seconds"] > 2.5

    with page_server() as url:
        asyncio.run(case(url))


def test_slow_model_does_not_end_the_session_early(tmp_path):
    class Slow(Fake):
        async def decide(self, task, image):
            await asyncio.sleep(6)
            return await super().decide(task, image)

    async def case(url):
        db, plan = start(tmp_path, url, minutes=1)
        t = db.tasks(plan["id"])[0]
        t["seconds"] = 55
        with db.tx():
            db.put("task", t)
        await Worker(db, Slow()).tick()
        saved = db.get(t["id"])
        # Six more seconds of waiting would have crossed the minute.
        assert len(saved["events"]) == 1 and "cutoff_ms" not in saved

    with page_server() as url:
        asyncio.run(case(url))


def test_workbench_shows_ledger_and_both_strategies_ask_for_it(tmp_path):
    from fastapi.testclient import TestClient

    from unknownplayer.api import create_app
    from unknownplayer.schema import FeedbackDecision

    assert {"last_result", "gain", "progress"} <= set(FeedbackDecision.model_fields)

    async def case(url):
        db, plan = start(tmp_path, url)
        await Worker(db, Fake()).tick()
        db.db.close()

    with page_server() as url:
        asyncio.run(case(url))
    with TestClient(create_app(tmp_path, run=False), "http://127.0.0.1") as web:
        row = next(t for t in web.get("/v1/state").json()["tasks"] if t["events"])
    assert row["patience"]["max"] and row["wall"] and row["events"][0]["played"]
