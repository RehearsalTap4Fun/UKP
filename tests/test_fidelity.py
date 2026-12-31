"""All identities, actions and controls below are synthetic. No browser or model."""

import json
from copy import deepcopy

import pytest

from unknownplayer.fidelity import compare


def tap(at, label="A", *, role="button", clickable=True, changed=True, kind="click"):
    target = {"role": role, "text": label, "clickable": clickable}
    return {
        "at": at,
        "kind": kind,
        "target": target,
        "changed": changed,
        "x": 0.2,
        "y": 0.5,
    }


def human(person, events=(), **fields):
    row = {
        "id": f"h{person}",
        "source": "human",
        "person": str(person),
        "group": "tune",
        "project": "g",
        "version": "v",
        "revision": 2,
        "insider": False,
        "started": 100,
        "minutes": 2,
        "seconds": 120,
        "state": "done",
        "end": "limit",
        "events": list(events),
    }
    return {**row, **fields}


def sim(person, events=(), **fields):
    steps = []
    last = 0
    for seq, event in enumerate(events, 1):
        step = dict(event, seq=seq, decision=seq, input_sent=True)
        step["elapsed"] = step.pop("at")
        step["played"] = step["elapsed"] - last
        last = step["elapsed"]
        steps.append(step)
    task = {
        "id": f"s{person}",
        "project": "g",
        "build": {"id": "g", "version": "v", "revision": 2},
        "player": {"id": str(person)},
        "mode": "natural",
        "created": 100,
        "minutes": 2,
        "seconds": 120,
        "state": "done",
        "finish": "达到计划时长",
        "events": steps,
    }
    return {**task, **fields}


def data(h, s, **settings):
    return compare(
        h,
        s,
        **{
            "same_start": True,
            "permutations": 59,
            "bootstrap": 19,
            "splits": 9,
            **settings,
        },
    )


def test_only_first_natural_session_counts_even_if_interrupted():
    h = [
        human("a", started=90),
        human("a", started=1, state="error", end="error"),
        human("b", insider=True),
        human("c"),
        human("d", group="check"),
    ]
    s = [
        sim("a", created=2),
        sim("a", created=1, finish="达到步数上限"),
        sim("b", parent="old"),
        sim("c", mode="target"),
        sim("d"),
        sim("e", state="cancelled"),
        sim("f", prior_steps=4),
    ]
    r = data(h, s)
    assert r["blocked"] == []
    assert r["human"]["people"] == r["sim"]["people"] == 1
    assert r["human"]["excluded"] == {
        "duplicate": 1,
        "insider": 1,
        "group": 1,
        "interrupted": 1,
    }
    assert r["sim"]["excluded"] == {
        "duplicate": 1,
        "steps": 1,
        "continuation": 2,
        "targeted": 1,
        "interrupted": 1,
    }
    assert all(x["status"] == "证据不足" for x in r["metrics"].values())


@pytest.mark.parametrize(
    "human_fields,sim_fields,settings,reason",
    [
        ({"version": "other"}, {}, {}, "different_build"),
        ({}, {"build": {"version": "v", "revision": 3}}, {}, "different_build"),
        ({"project": "other"}, {}, {}, "different_build"),
        ({"version": ""}, {}, {}, "unknown_build"),
        ({}, {}, {"same_start": False}, "unconfirmed_start"),
        ({"start": "a"}, {"start": "b"}, {}, "different_start"),
        ({"minutes": None}, {"minutes": None}, {}, "no_horizon"),
    ],
)
def test_refuse_incomparable_runs(human_fields, sim_fields, settings, reason):
    r = data([human(1, **human_fields)], [sim(1, **sim_fields)], **settings)
    assert reason in r["blocked"]
    assert len(r["metrics"]) == 7
    assert all(
        m["gap"] is None and m["status"] == "证据不足" for m in r["metrics"].values()
    )


def test_cross_group_reuse_blocks_check_and_tune():
    h = [human("a"), human("a", group="check"), human("b", group="check")]
    for group in ("tune", "check"):
        assert "group_overlap" in data(h, [sim(1)], group=group)["blocked"]
    assert data(h[1:], [sim(1)], group="check")["human"]["people"] == 2


def test_right_censoring_ties_risk_sets_and_unscheduled_maximum():
    # A death and a censoring at 12. The other side catches up before 30.
    h = [human(1, end="left", seconds=12), human(2, seconds=12), human(3)]
    s = [sim(1, seconds=23, finish="主动弃游"), sim(2), sim(3, minutes=1)]
    r = data(h, s)
    assert r["horizon"] == 60
    leave = r["metrics"]["leaving"]
    assert leave["gap"] == pytest.approx(1 / 3)
    assert [p["at"] for p in leave["points"]] == [30, 60]
    point = leave["points"][0]
    assert point["gap"] == pytest.approx(0)
    assert (point["human_risk"], point["sim_risk"]) == (1, 2)
    assert point["human"] == pytest.approx(2 / 3)
    assert {p["at"] for p in leave["curve"]} >= {0, 12, 23, 60}
    assert "few_exits" in leave["reasons"]


def test_explicit_shorter_window_cuts_events_and_censors_later_voluntary_stop():
    h = [human(1, [tap(1), tap(44, "B"), tap(45, "C"), tap(46, "D")], minutes=None)]
    s = [sim(2, [tap(1)], minutes=None, seconds=49, finish="玩家主动结束")]
    r = data(h, s, horizon=45)
    assert r["metrics"]["leaving"]["gap"] == 0
    assert r["metrics"]["leaving"]["events"] == [0, 0]
    assert [p["at"] for p in r["metrics"]["breadth"]["points"]] == [30, 45]
    assert r["metrics"]["breadth"]["gap"] == 1
    assert r["human"]["inputs"] == 3


def test_early_censoring_does_not_invent_a_tail_or_a_failure():
    h = [human(1, [tap(4)], seconds=10)]
    s = [sim(1, [tap(4)], seconds=20, finish="玩家主动结束")]
    r = data(h, s)
    for name in ("leaving", "breadth"):
        assert r["metrics"][name]["points"][-1]["human"] is None
        assert r["metrics"][name]["points"][-1]["gap"] is None
    assert r["metrics"]["leaving"]["gap"] == 0
    assert r["metrics"]["breadth"]["gap"] is None


def test_clock_counts_wait_look_and_intercept_once_not_wall_time():
    h = [human(1, [tap(3), tap(14.33, "B")])]
    task = sim(1, skipped_count=1, rejections=[{"decision": 3, "input_sent": False}])
    task["events"] = [
        dict(tap(3), seq=1, elapsed=3, played=3, input_sent=True, decision=1),
        {"kind": "look", "seq": 2, "played": 0.33, "decision": 2, "input_sent": False},
        {"kind": "wait", "seq": 3, "played": 5, "decision": 4, "input_sent": False},
        dict(tap(8, "B"), seq=4, played=3, decision=5, input_sent=True),
        {"kind": "stop", "seq": 5, "played": 3, "decision": 6, "input_sent": False},
    ]
    for event in task["events"]:
        event.pop("at", None)
    for has_total in (False, True):
        if has_total:
            task["events"][2]["elapsed"] = 11.33
            task["events"][3]["elapsed"] = 14.33
        r = data(h, [task])
        assert r["sim"]["inputs"] == 2
        assert r["metrics"]["pace"]["gap"] == 0
        assert r["metrics"]["choice"]["gap"] == 0


def test_bad_times_and_missing_receipts_never_become_immediate_inputs():
    rows = [human(1, [tap(9), tap(1)]), human(2, [tap(float("nan"))]), human(3)]
    tasks = [sim(1), sim(2), sim(3)]
    tasks[0]["events"] = [{"kind": "click", "input_sent": True}]
    tasks[1]["events"] = [{"kind": "click", "input_sent": False, "played": 3}]
    r = data(rows, tasks)
    assert r["human"]["excluded"]["invalid_time"] == 2
    assert r["sim"]["excluded"]["invalid_time"] == 1
    assert r["sim"]["inputs"] == 0
    json.dumps(r, allow_nan=False)


def test_equal_weight_and_separate_denominators_for_click_failures():
    many = [tap(i, "A", changed=False) for i in range(1, 10)]
    h = [human(1, many), human(2, [tap(2, "B"), tap(8, "B")])]
    s = [sim(1, [tap(1), tap(2)])]
    m = data(h, s)["metrics"]
    assert m["pace"]["gap"] == pytest.approx(0.5)
    assert m["choice"]["gap"] == pytest.approx(0.5)
    assert m["unresponsive"]["gap"] == pytest.approx(0.5)
    assert m["unresponsive"]["within"] == {"human": 1, "sim": None, "ratio": None}
    assert m["miss"]["gap"] == 0


def test_unknown_canvas_and_drag_are_not_bad_clicks():
    events = [
        tap(1, changed=None),
        tap(2, clickable=False, changed=False),
        tap(3, changed=False),
        tap(4, role="canvas", clickable=False),
        dict(tap(5), target=None),
        tap(6, clickable=False, kind="drag"),
        tap(7, kind="scroll"),
        tap(8, kind="nickname", role="input"),
    ]
    h = [human(1, events)]
    s = [sim(1, [tap(1)])]
    r = data(h, s)
    assert r["human"]["unknown"] == {"target": 2, "changed": 1}
    assert r["metrics"]["miss"]["gap"] == pytest.approx(1 / 3)
    assert r["metrics"]["unresponsive"]["gap"] == 1
    assert r["metrics"]["unresponsive"]["people"] == [1, 1]
    assert r["human"]["inputs"] == 8


def test_number_normalization_distinguishes_role_and_repeated_controls():
    h = [
        human(1, [tap(1, "关卡 12"), tap(3, "关卡 13"), tap(5, "关卡 14", role="tab")])
    ]
    s = [sim(1, [tap(3, "关卡 99")])]
    m = data(h, s)["metrics"]
    assert m["choice"]["gap"] == pytest.approx(1 / 3)
    assert m["breadth"]["gap"] == 1
    assert m["order"]["gap"] is None
    assert "common_controls" in m["order"]["reasons"]


def sequence(letters):
    return [tap(i, t) for i, t in enumerate(letters, 1)]


def test_reversed_first_use_and_breadth_after_departure():
    h = [human(1, sequence("ABACD"), seconds=6, end="left")]
    s = [sim(1, sequence("DCBAA") + [tap(40, "E")])]
    m = data(h, s)["metrics"]
    assert m["order"]["gap"] == 1
    assert [x["human"] for x in m["breadth"]["points"]] == [4] * 4
    assert [x["sim"] for x in m["breadth"]["points"]] == [4, 5, 5, 5]
    assert m["breadth"]["gap"] == 0.75


def test_no_common_triplet_is_not_a_perfect_order_match():
    h = [human(i, sequence("ABC")) for i in range(8)]
    s = [sim(i, sequence("ABD")) for i in range(8)]
    m = data(h, s)["metrics"]["order"]
    assert m["gap"] is None
    assert m["status"] == "证据不足"
    assert "common_controls" in m["reasons"]


def test_constant_human_reference_is_not_a_zero_ratio():
    h = [human(i, sequence("ABC")) for i in range(8)]
    s = [sim(i, sequence("ABC")) for i in range(8)]
    r = data(h, s)
    for m in r["metrics"].values():
        assert m["status"] == "证据不足"
        assert m["within"]["ratio"] is None
        assert "zero_reference" in m["reasons"]
    assert r["metrics"]["leaving"]["events"] == [0, 0]


def test_identity_groups_are_not_disclosed_and_input_is_immutable():
    private = "DO_NOT_EXPOSE"
    events = [dict(tap(2, private), label=private, observation=private, before=private)]
    h = [human(private, events, why=private)]
    s = [sim(private, events)]
    saved = deepcopy((h, s))
    r = data(h, s)
    assert (h, s) == saved
    assert private not in json.dumps(r, ensure_ascii=False, allow_nan=False)
    assert "达到" not in json.dumps(r, ensure_ascii=False)
    assert set(r["metrics"]) == {
        "leaving",
        "pace",
        "choice",
        "order",
        "breadth",
        "unresponsive",
        "miss",
    }


def test_matched_marginals_but_collapsed_personal_choices_are_detected():
    # Both groups are 50:50 in aggregate. Each human favors one control.
    h = [human(i, sequence("AAAA" if i % 2 else "BBBB")) for i in range(16)]
    s = [sim(i, sequence("ABAB")) for i in range(16)]
    r = data(h, s, permutations=999, seed=86)
    m = r["metrics"]["choice"]
    assert m["gap"] == 0
    assert m["within"]["human"] == pytest.approx(64 / 120)
    assert m["within"]["ratio"] == 0
    assert m["status"] == "明显不同"
    assert m["adjusted"]["gap"] == 1
    assert m["adjusted"]["within"] <= 0.05


def test_zero_sim_exits_are_uncertain_unless_difference_is_detectable():
    h = [human(i, end="left", seconds=43) if i < 2 else human(i) for i in range(8)]
    s = [sim(i) for i in range(8)]
    m = data(h, s, permutations=399)["metrics"]["leaving"]
    assert m["gap"] == 0.25
    assert m["within"]["ratio"] == 0
    assert m["status"] == "证据不足"
    assert "few_exits" in m["reasons"]
    many = [human(i, end="left", seconds=43) for i in range(12)]
    m = data(many, [sim(i) for i in range(12)], permutations=999)["metrics"]["leaving"]
    assert m["status"] == "明显不同"
    assert m["within"]["ratio"] is None


def test_missing_majority_is_distinct_from_few_people():
    def actions(i):
        return [tap(1, changed=bool(i % 2))] + [tap(j, changed=None) for j in (2, 3)]

    h = [human(i, actions(i)) for i in range(8)]
    s = [sim(i, actions(i)) for i in range(8)]
    m = data(h, s)["metrics"]["unresponsive"]
    assert m["people"] == [8, 8]
    assert m["status"] == "证据不足"
    assert "missing_majority" in m["reasons"]
    assert "few_people" not in m["reasons"]


def test_independent_person_sampling_and_reproducibility():
    h = [human(i, sequence("AAA" if i % 2 else "BBB")) for i in range(8)]
    s = [sim(i, sequence("AAA" if i % 2 else "BBB")) for i in range(8)]
    report = data(h, s, seed=43, bootstrap=99)
    assert report == data(h, s, seed=43, bootstrap=99)
    m = report["metrics"]["choice"]
    assert m["status"] == "看不出不同"
    assert m["within"]["ratio"] == pytest.approx(1)
    assert m["split"]["count"] == 9
    assert m["split"]["median"] in {0, 0.5, 1}
    assert m["bootstrap"]["count"] == 99
    assert all(v * 8 == round(v * 8) for v in m["bootstrap"]["interval90"])
    assert m["bootstrap"]["interval90"][1] > 0


def test_sampling_is_independent_of_list_order_and_global_randomness():
    h = [human(i, sequence("ABC" if i % 3 else "CAB")) for i in range(11)]
    s = [sim(i, sequence("ABC" if i % 2 else "BAC")) for i in range(9)]
    assert data(h, s) == data(h[::-1], s[::-1])


def test_an_explicit_start_id_is_enough_but_wrong_snapshot_is_not():
    h = [human(1, start="new")]
    s = [sim(1, start="new", source="sim")]
    assert not compare(h, s)["blocked"]
    s[0]["build"]["id"] = "other"
    assert "different_build" in compare(h, s)["blocked"]


def test_a_small_fraction_of_comparable_players_does_not_enable_an_order_verdict():
    h = [human(0, sequence("ABC"))] + [
        human(i, sequence("XYZ" if i % 2 else "YXZ")) for i in range(1, 10)
    ]
    s = [sim(i, sequence("ABC" if i % 2 else "BAC")) for i in range(10)]
    m = data(h, s)["metrics"]["order"]
    assert m["people"] == [1, 10]
    assert m["status"] == "证据不足"
    assert "few_people" in m["reasons"]
    assert m["gap"] == pytest.approx(1 / 6)


def test_rejection_positions_fill_missing_decision_numbers_without_a_phantom_tap():
    task = sim(1, skipped_count=2, rejections=[{"decision": 2}, {"decision": 3}])
    task["events"] = [{**tap(4), "played": 4}, {**tap(14), "played": 4}]
    for e in task["events"]:
        del e["at"]
    r = data([human(1, [tap(4), tap(14)])], [task])
    assert not r["blocked"]
    assert r["sim"]["inputs"] == 2
    assert r["metrics"]["pace"]["gap"] == 0


def test_reject_invalid_options_explicitly():
    for kwargs in (
        {"horizon": 0},
        {"horizon": float("inf")},
        {"permutations": 0},
        {"splits": 1.5},
        {"bootstrap": False},
        {"group": "all"},
    ):
        with pytest.raises(ValueError):
            compare([], [], **kwargs)
    for invalid in ({"same_start": "false"}, {"seed": None}):
        with pytest.raises(TypeError):
            compare([], [], **invalid)


def test_exact_small_sample_randomization_corrects_both_tests():
    # Of 20 assignments, two completely separate the groups. There are
    # 14 hypotheses, including metrics that cannot be estimated here.
    h = [human(i, sequence("AAA")) for i in range(3)]
    s = [sim(i, sequence("BBB")) for i in range(3)]
    m = data(h, s)["metrics"]["choice"]
    assert m["p"]["gap"] == pytest.approx(2 / 20)
    assert m["adjusted"]["gap"] == 1
    assert m["p"]["within"] == 1
    assert m["status"] == "证据不足"
