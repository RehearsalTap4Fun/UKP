"""Feedback checks use synthetic personal images, never pilot data or a model."""

import io
from hashlib import sha256

import pytest
from PIL import Image, ImageDraw
from test_runtime import action
from test_vision_runtime import Screen, response, run

from unknownplayer.analysis import segment_stats
from unknownplayer.api import public_events
from unknownplayer.patience import ledger
from unknownplayer.schema import VisualFeedbackDecision
from unknownplayer.vision import Gaze, composite, ellipse, peripheral
from unknownplayer.visual_feedback import visible_change


def decision_image(image, centers):
    regions = [ellipse(image.size, pt) for pt in centers]
    out = io.BytesIO()
    composite(image, peripheral(image), regions, []).save(out, "PNG")
    data = out.getvalue()
    view = {"size": image.size, "regions": regions, "digest": sha256(data).hexdigest()}
    return view, data


def test_high_contrast_refocus_cannot_simulate_a_scene_transition():
    image = Image.new("RGB", (320, 360), "black")
    for y in range(0, 360, 90):
        ImageDraw.Draw(image).rectangle((0, y, 319, y + 44), fill="white")
    left = [(0.33, y) for y in (0.0625, 0.3125, 0.5625, 0.8125)]
    right = [(0.67, y) for y in (0.1875, 0.4375, 0.6875, 0.9375)]
    first, a = decision_image(image, left)
    second, b = decision_image(image, right)
    assert a != b
    assert not visible_change(first, second, a, b, (0.5, 0.3125))


def test_visible_status_light_switch_and_mismatched_personal_images():
    image = Image.new("RGB", (320, 360), "#c02040")
    point = (0.5, 0.5)
    first, a = decision_image(image, [point])
    ImageDraw.Draw(image).rectangle((130, 150, 190, 210), fill="#40c030")
    second, b = decision_image(image, [point])
    assert visible_change(first, second, a, b, point)
    assert not visible_change(first, second, b, a, point)
    assert not visible_change(first, second, None, b, point)


def test_old_plan_refocusing_does_not_confirm_an_input_or_spend_its_verdict(tmp_path):
    # The map was there before the click. Reading it for the first time is useful,
    # but does not establish that the door opened.
    impression = response(
        "look", "有效果", observation="右侧看见地图", memory="地图在右侧"
    ).model_copy(
        update={
            "prior_result": "met",
            "prior_evidence": "看见地图了",
            "progress": "closer",
        }
    )
    task, screen, model = run(
        tmp_path,
        [
            response("click", "无", observation="门上有锁", expected="门打开"),
            impression,
            response("wait", "没反应"),
        ],
        old_feedback=True,
    )
    assert task["state"] == "done", task["message"]
    first, look, final = task["events"]
    assert look["feedback"]["result"] == look["feedback"]["progress"] == "unknown"
    assert look["last_result"] == "不确定" and "response_to" not in look
    assert look["observation"] == "右侧看见地图" and look["memory"] == "地图在右侧"
    assert model.contexts[2]["previous"]["event"] == 1
    assert model.contexts[2]["previous"]["observation"] == "门上有锁"
    assert screen.sent == ["click", "wait"]
    assert final["response_to"] == first["id"]
    assert segment_stats(task)["feedback"]["unmet"] == 1
    assert ledger(task)["steps"][-1]["changes"] == [
        {"points": -1, "reason": "第 1 步没反应"}
    ]


@pytest.fixture
def banner(tmp_path, monkeypatch):
    """A new banner is visible in the periphery, then covered by the sharp area."""
    original = Gaze.observe

    def observe(self, data, masks, scene):
        view = original(self, data, masks, scene)
        centers = [(0.5, 0.5), (0.5, 0.18) if self.step >= 2 else (0.5, 0.8)]
        with Image.open(io.BytesIO(data)) as source:
            meta, view.png = decision_image(source, centers)
        view.regions = meta["regions"]
        return view

    monkeypatch.setattr(Gaze, "observe", observe)

    def play(*rows, reset=False, revert=False, partial=False):
        class Display(Screen):
            @property
            def scene(self):
                # The click itself may open a new scene. A later reset breaks it.
                return min(self.checkpoints, 2 if reset else 1)

            async def frame(self, observe=True):
                image = Image.new("RGB", (440, 820), "black")
                if self.sent and not (revert and self.checkpoints >= 2):
                    # In the partial case different tiles are missing on each
                    # look. Only a union of the two would reach the threshold.
                    left = 55 if partial and self.checkpoints == 1 else 0
                    ImageDraw.Draw(image).rectangle((left, 0, 439, 204), fill="#303030")
                out = io.BytesIO()
                image.save(out, "PNG")
                return out.getvalue()

            async def fresh(self, image, a):
                return True

        task, screen, model = run(
            tmp_path,
            [response("click", "无"), *rows],
            adapter=Display,
            old_feedback=True,
        )
        assert task["state"] == "done", task["message"]
        return task, screen, model

    return play


def banner_claim(**changes):
    claim = VisualFeedbackDecision(
        **response("wait", "有效果", gain="小进展").model_dump(),
        evidence_x=0.5,
        evidence_y=0.18,
    )
    return claim.model_copy(
        update={
            "prior_result": "met",
            "prior_evidence": "上方出现通关提示",
            "progress": "closer",
            **changes,
        }
    )


@pytest.mark.parametrize("evidence", ["面板有通关提示", ""])
def test_personal_judgment_survives_misreading_and_only_settles_once(
    tmp_path, evidence
):
    # The screen never changed. The player believes a pre-existing sign is new.
    claim = banner_claim(
        kind="look",
        gain="大进展",
        prior_evidence=evidence,
        memory="我已经通关",
        memory_status="supported",
    )
    task, _, model = run(
        tmp_path, [response("click", "无"), claim, banner_claim(kind="wait")]
    )
    first, look, repeated = task["events"]
    assert look["feedback"]["result"] == "met"
    assert look["feedback"]["progress"] == "closer"
    assert look["last_result"] == "有效果" and look["gain"] == "大进展"
    assert look["response_to"] == first["id"] and "response_to" not in repeated
    assert "feedback_check" not in look and "look_transition" not in look
    assert [c["points"] for row in ledger(task)["steps"] for c in row["changes"]] == [3]
    context = model.contexts[-1]
    assert context["previous"] is None
    assert any(
        m["text"] == "我已经通关" and m["status"] == "supported"
        for m in context["memory"]
    )
    recent = context["recent"][-1]
    assert recent["last_result"] == "有效果" and recent["gain"] == "大进展"
    assert recent["feedback"]["result"] == "met"
    assert "evidence_point" not in recent and "evidence_point" not in recent["feedback"]


@pytest.mark.parametrize("looks", [1, 2])
def test_look_preserves_the_transition_until_one_clear_response(banner, looks):
    task, screen, model = banner(
        *[response("look", "不确定", x=0.5, y=0.18) for _ in range(looks)],
        banner_claim(),
        banner_claim(kind="stop", gain="大进展"),
    )
    first, *uncertain, final, repeat = task["events"]
    assert screen.sent == ["click", "wait", "stop"]
    assert all(e["feedback"]["result"] == "unknown" for e in uncertain)
    assert model.contexts[-2]["previous"]["event"] == first["seq"]
    assert all("look_transition" not in e for e in model.contexts[-2]["recent"])
    assert all("look_transition" not in e for e in public_events(task))
    assert final["feedback"]["result"] == "met"
    assert final["feedback_check"]["inherited_from"] == uncertain[0]["seq"]
    assert final["last_result"] == "有效果" and final["gain"] == "小进展"
    assert [e["response_to"] for e in task["events"] if "response_to" in e] == [
        first["id"]
    ]
    assert model.contexts[-1]["previous"] is None
    assert "feedback" not in repeat and repeat["gain"] == "无"
    assert [e["seq"] for e in public_events(task) if "feedback" in e] == [final["seq"]]
    assert segment_stats(task)["feedback"]["met"] == 1
    assert [c for row in ledger(task)["steps"] for c in row["changes"]] == [
        {"points": 1, "reason": "小进展"}
    ]


def test_look_verdict_is_final_even_when_the_next_decision_repeats_it(banner):
    task, _, model = banner(
        response("look", "不确定"),
        banner_claim(kind="look"),
        banner_claim(),
    )
    first, _, settled, repeat = task["events"]
    assert settled["response_to"] == first["id"]
    assert settled["feedback"]["result"] == "met"
    assert model.contexts[-1]["previous"] is None
    assert "response_to" not in repeat and "feedback" not in repeat
    # Credit the original click when its result first becomes clear, never twice.
    assert [
        (s["seq"], c["points"]) for s in ledger(task)["steps"] for c in s["changes"]
    ] == [(settled["seq"], 1)]


def test_inheriting_while_clicking_starts_a_new_feedback_opportunity(banner):
    task, _, model = banner(
        response("look", "不确定"),
        banner_claim(kind="click"),
        response("wait", "没反应"),
    )
    first, _, second, final = task["events"]
    assert second["response_to"] == first["id"] and second["input_sent"]
    assert model.contexts[-1]["previous"]["event"] == second["seq"]
    assert final["response_to"] == second["id"]
    stats = segment_stats(task)["feedback"]
    assert stats["met"] == stats["unmet"] == 1 and stats["assessed"] == 2


def test_only_duplicate_verdict_rewards_are_suppressed(tmp_path):
    task, _, _ = run(
        tmp_path,
        [
            response("click", "有效果", gain="小进展"),
            response("wait", "没反应"),
            response("wait", "无", gain="大进展"),
        ],
    )
    assert [e["gain"] for e in task["events"]] == ["小进展", "无", "大进展"]


@pytest.mark.parametrize(
    "case",
    [
        "unclear",
        "elsewhere",
        "no-words",
        "progress-only",
        "doubt",
        "partial",
        "reverted",
        "reset",
        "new-input",
        "wait",
        "rejected",
    ],
)
def test_look_transition_cannot_confirm_an_unrelated_claim(banner, case):
    changes = {
        "unclear": {"evidence_x": 0.05},
        "elsewhere": {"evidence_y": 0.5},
        "no-words": {"prior_evidence": ""},
        "progress-only": {"last_result": "不确定", "prior_result": "unknown"},
        "doubt": {"issue": "识别存疑"},
    }.get(case, {})
    extra = {
        "new-input": [response("click", "不确定")],
        "wait": [response("wait", "不确定")],
        "rejected": [response("click", "不确定", label="受保护")],
    }.get(case, [])
    task, _, _ = banner(
        response("look", "不确定"),
        *extra,
        banner_claim(**changes),
        reset=case == "reset",
        revert=case == "reverted",
        partial=case == "partial",
    )
    final = task["events"][-1]
    assert final["feedback"]["result"] == "unknown"
    assert final["feedback"]["progress"] == "unknown"
    assert final["last_result"] == "不确定" and final["gain"] == "无"
    assert not any(e.get("response_to") for e in task["events"])


@pytest.mark.parametrize(
    "change,expected",
    [
        ("refocus", "unknown"),
        ("background", "unknown"),
        ("pulse", "unknown"),
        ("strong-pulse", "unknown"),
        ("label", "met"),
        ("small-counter", "met"),
        ("transition", "met"),
        ("after-look", "met"),
    ],
)
def test_positive_feedback_needs_comparable_player_evidence(
    tmp_path, monkeypatch, change, expected
):
    def frame(second):
        image = Image.new("RGB", (440, 820), "#102030")
        draw = ImageDraw.Draw(image)
        if change == "small-counter":
            draw.rectangle((165, 389, 270, 432), fill="#e0e0e0")
            draw.text((199, 403), "2" if second else "1", fill="#999999", font_size=14)
        else:
            color = "#555555" if change == "strong-pulse" else "#b0b0b0"
            draw.text((190, 403), "OPEN", fill=color)
        if second:
            if change == "transition":
                draw.rectangle((0, 0, 439, 819), fill="white")
            if change == "background":
                draw.rectangle((270, 155, 369, 212), fill="white")
            if change in {"label", "pulse", "strong-pulse", "after-look"}:
                draw.rectangle((185, 398, 250, 419), fill="#102030")
                if change in {"label", "after-look"}:
                    draw.text((190, 403), "CLOSED", fill="white")
                else:
                    draw.text((190, 403), "OPEN", fill="#d0d0d0")
        out = io.BytesIO()
        image.save(out, "PNG")
        return out.getvalue()

    class Display(Screen):
        async def frame(self, observe=True):
            return frame(bool(self.sent))

        async def fresh(self, image, a):
            return True

    # Hold the evidence location sharp across both views, except for the
    # deliberately newly visible label and a whole scene transition.
    original = Gaze.observe

    def observe(self, data, masks, scene):
        view = original(self, data, masks, scene)
        shifted = change in {"refocus", "transition"} and self.step == 0
        center = (0.2, 0.8) if shifted else (0.46, 0.5)
        view.regions = [ellipse(view.size, p) for p in (center, (0.7, 0.22))]
        with Image.open(io.BytesIO(data)) as source:
            out = io.BytesIO()
            composite(source, peripheral(source), view.regions, masks).save(out, "PNG")
        view.png = out.getvalue()
        return view

    monkeypatch.setattr(Gaze, "observe", observe)
    claim = VisualFeedbackDecision(
        **action(kind="wait", last_result="有效果", gain="小进展").model_dump(),
        scene="入口",
        prior_result="met",
        prior_evidence="看到标牌变了",
        progress="closer",
        evidence_x=0.46,
        evidence_y=0.5,
        memory_status="hypothesis",
        memory_revises=0,
        memory_used=0,
    )
    rows = [response("click", "无", x=0.7, y=0.22)]
    if change == "after-look":
        rows.append(response("look", "不确定"))
    task, _, model = run(
        tmp_path,
        [*rows, claim, response("stop", "无")],
        adapter=Display,
        old_feedback=True,
    )
    assert task["state"] == "done", task["message"]
    first, result = task["events"][0], task["events"][-2]
    assert result["feedback"]["result"] == expected
    assert result["feedback"]["event_id"] == first["id"]
    assert result["last_result"] == ("有效果" if expected == "met" else "不确定")
    assert result["gain"] == ("小进展" if expected == "met" else "无")
    assert ("response_to" in result) == (expected == "met")
    check = result["feedback_check"]
    assert check["point"] == [0.46, 0.5]
    assert check["supported"] == (expected == "met")
    assert check["reported"]["prior_result"] == "met"
    assert "feedback_check" not in model.contexts[-1]["recent"][-1]
    assert "feedback_check" not in list(public_events(task))[-2]
    assert model.contexts[-1]["recent"][-1]["feedback"]["result"] == expected
    assert segment_stats(task)["feedback"][expected] == 1


def test_full_view_and_classic_still_use_the_players_own_result(tmp_path):
    enhanced = response("wait", "有效果").model_copy(
        update={
            "prior_result": "met",
            "prior_evidence": "地图出现",
            "progress": "closer",
        }
    )
    task, _, model = run(
        tmp_path / "full", [response("click", "无"), enhanced], vision_policy="full"
    )
    result = task["events"][-1]
    assert result["feedback"]["result"] == "met" and "feedback_check" not in result
    assert "observation" not in model.contexts[-1]["previous"]
    task, _, _ = run(
        tmp_path / "classic",
        [{"kind": "click"}, {"kind": "wait", "last_result": "有效果"}],
        player_policy="classic",
    )
    result = task["events"][-1]
    assert result["last_result"] == "有效果" and "feedback_check" not in result
