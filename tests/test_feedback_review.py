"""The same six fictional outcomes, independently of where the player looked."""

import asyncio
import io
from copy import deepcopy
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from test_vision_runtime import Screen, response, run
from test_visual_feedback import banner_claim, decision_image

from unknownplayer.api import create_app
from unknownplayer.feedback_review import classify
from unknownplayer.gateway import Subscription, player_context
from unknownplayer.grouping import model_rows
from unknownplayer.patience import ledger
from unknownplayer.store import Store
from unknownplayer.vision import Gaze


def test_pulsing_or_disappearing_text_is_not_new_evidence():
    def patch(shade):
        image = Image.new("RGB", (64, 32), "black")
        ImageDraw.Draw(image).text((2, 6), "STORED", font_size=13, fill=shade)
        return image

    assert classify(patch("#666666"), patch("white")) != "new"
    assert classify(patch("white"), patch("black")) == "unknown"
    assert classify(patch("black"), patch("black")) == "unknown"


class Reward(Screen):
    case = "new"
    layout = 0

    async def frame(self, observe=True):
        # Bottom control, top result. The following operation has a different target.
        image = Image.new("RGB", (440, 820), "#213246")
        draw = ImageDraw.Draw(image)
        if not self.sent or self.case == "existing":
            draw.rectangle((176, 395, 264, 425), fill="orange")
        if self.case == "scroll" and self.sent:
            self.layout = 1
        old = self.case in {"existing", "cancel"}
        arrived = bool(self.sent) and (self.case != "delayed" or self.checkpoints >= 2)
        if old or arrived:
            draw.text((197, 139), "STORED", font_size=14, fill="white")
        if self.case == "automatic":
            draw.rectangle((184, 135, 256, 160), fill="#213246")
            draw.text(
                (202, 139), "11" if self.sent else "10", font_size=14, fill="white"
            )
        stream = io.BytesIO()
        image.save(stream, "PNG")
        return stream.getvalue()

    async def fresh(self, image, a):
        return True


def play(folder, case, **changes):
    display = type("Display", (Reward,), {"case": case})
    rows = [response("click", "无", x=0.5, y=0.5, label="领取", expected="领取道具")]
    if case == "delayed":
        rows.append(response("look", "不确定", x=0.5, y=0.18))
    rows += [banner_claim(**changes), response("stop", "无")]
    task, _, _ = run(folder, rows, adapter=display)
    assert task["state"] == "done"
    return task


def client_for(folder):
    return TestClient(
        create_app(folder, run=False),
        base_url="http://127.0.0.1",
        headers={"x-workbench": "local"},
    )


def report(client, task):
    row = client.get("/v1/reports/" + task["plan"])
    assert row.status_code == 200
    return row.json()["tasks"][0]["report"]["feedback_checks"]


@pytest.mark.parametrize(
    "case,expected",
    [
        ("new", "new"),
        ("existing", "existing"),
        ("cancel", "existing"),
        ("automatic", "new"),
        ("scroll", "unknown"),
        ("delayed", "new"),
    ],
)
def test_report_compares_the_original_input_with_the_observed_location(
    tmp_path, case, expected
):
    task = play(tmp_path, case)
    with client_for(tmp_path) as c:
        checks = report(c, task)
        assert len(checks) == 1
        check = checks[0]
        assert check["event"] == 1 and check["observed"] == (
            3 if case == "delayed" else 2
        )
        assert check["status"] == expected
        assert check["delayed"] is (case == "delayed")
        # Even a new counter cannot establish what caused the increase.
        assert check["achievement"] == check["causation"] == "unknown"
        if case in ("new", "cancel"):
            assert check["reaction"] == "changed"
        assert "feedback_checks" not in c.get("/v1/state").text
        assert "feedback_checks" not in task["report"]


@pytest.mark.parametrize(
    "area, reaction, status",
    [
        ([0, 0, 80, 80], "changed", "new"),
        ([150, 380, 300, 450], "unknown", "new"),
        ([150, 120, 300, 180], "changed", "unknown"),
        ([0, 0, 440, 820], "unknown", "unknown"),
    ],
)
@pytest.mark.parametrize("when", ["after", "look", "observation"])
def test_local_scroll_alignment_is_separate_for_control_and_evidence(
    tmp_path, area, reaction, status, when
):
    class Scrolling(Reward):
        case = "delayed"
        calls = 0

        async def frame(self, observe=True):
            self.calls += 1
            # before/after click, before/after look, then before final assessment.
            moved = self.calls == {"after": 2, "look": 4, "observation": 5}[when]
            self.scroll_regions = [area] if moved else []
            if moved:
                self.layout += 1
            return await super().frame(observe)

    rows = [
        response("click", "无", x=0.5, y=0.5),
        response("look", "不确定", x=0.5, y=0.18),
        banner_claim(),
        response("stop", "无"),
    ]
    task, _, _ = run(tmp_path, rows, adapter=Scrolling)
    with client_for(tmp_path) as c:
        check = report(c, task)[0]
        assert check["reaction"] == reaction and check["status"] == status
        assert check["delayed"] is (status == "new")
        assert "scroll_regions" not in c.get("/v1/state").text
        assert "scroll_regions" not in c.get("/v1/reports/" + task["plan"]).text


def test_scrolling_one_list_does_not_invalidate_a_stationary_result(tmp_path):
    class ListScroll(Reward):
        async def frame(self, observe=True):
            self.scroll_regions = []
            if self.sent and not self.layout:
                self.layout = 1
                self.scroll_regions = [[150, 380, 300, 450]]
            return await super().frame(observe)

    task, _, _ = run(
        tmp_path,
        [
            response("scroll", "无", x=0.5, y=0.5),
            banner_claim(),
            response("stop", "无"),
        ],
        adapter=ListScroll,
    )
    with client_for(tmp_path) as c:
        check = report(c, task)[0]
    assert check["reaction"] == "unknown" and check["status"] == "new"


@pytest.mark.parametrize("movement", ["gap", "invalid", "missing", "unrelated-scroll"])
def test_unverified_movements_never_make_an_old_clue_look_new(tmp_path, movement):
    task = play(tmp_path, "new")
    original, observation, _ = task["events"]
    after = original["frame_record"]["after"]
    after["layout"] = 2 if movement == "gap" else 1
    observation["frame_record"]["before"]["layout"] = after["layout"]
    if movement != "missing":
        after["scroll_regions"] = (
            [[0, 0, 80, 80]] if movement != "invalid" else [[80, 80, 0, 0]]
        )
    if movement == "unrelated-scroll":
        original["kind"] = "scroll"
    db = Store(tmp_path)
    with db.tx():
        db.put("task", task)
    db.db.close()
    with client_for(tmp_path) as c:
        check = report(c, task)[0]
    assert check["status"] == check["reaction"] == "unknown"


def test_changing_focus_alone_cannot_change_review_or_player_history(tmp_path):
    task = play(tmp_path, "new")
    original = deepcopy(task)
    with client_for(tmp_path) as c:
        first = report(c, task)
    db = Store(tmp_path)
    with db.tx():
        for event in task["events"]:
            folder = tmp_path / "frames" / task["id"]
            with Image.open(folder / event["before"]) as image:
                meta, data = decision_image(image, [(0.1, 0.85)])
            (folder / event["vision"]["file"]).write_bytes(data)
            event["vision"].update(meta)
        assert any(
            a["vision"]["digest"] != b["vision"]["digest"]
            for a, b in zip(original["events"], task["events"])
        )
        db.put("task", task)
    db.db.close()
    with client_for(tmp_path) as c:
        assert report(c, task) == first
        export = c.get("/v1/export/" + task["plan"]).text
        assert "研究核对" in export and "模型复盘" in export
    assert original["memory"] == task["memory"]
    assert player_context(task) == player_context(original)
    assert ledger(task) == ledger(original)


def test_same_cross_position_claim_before_and_after_separation(tmp_path, monkeypatch):
    # The player reads the top for the first time only after clicking below.
    original = Gaze.observe

    def observe(self, data, masks, scene):
        view = original(self, data, masks, scene)
        centers = [(0.5, 0.5), (0.5, 0.18) if self.step else (0.5, 0.8)]
        with Image.open(io.BytesIO(data)) as source:
            meta, view.png = decision_image(source, centers)
        view.regions = meta["regions"]
        return view

    monkeypatch.setattr(Gaze, "observe", observe)
    rows = [response("click", "无"), banner_claim(), response("stop", "无")]
    old, _, baseline = run(tmp_path / "old", rows, adapter=Reward, old_feedback=True)
    new, _, current = run(tmp_path / "new", rows, adapter=Reward)
    assert [data for _, data in baseline.images] == [data for _, data in current.images]
    assert old["events"][1]["feedback"]["result"] == "unknown"
    assert new["events"][1]["feedback"]["result"] == "met"
    assert old["events"][1]["gain"] == "无" and new["events"][1]["gain"] == "小进展"
    with client_for(tmp_path / "old") as c:
        assert "feedback_checks" not in c.get("/v1/reports/" + old["plan"]).text
    with client_for(tmp_path / "new") as c:
        assert report(c, new)[0]["status"] == "new"


def test_next_click_cannot_supply_evidence_for_the_previous_one(tmp_path):
    class Later(Reward):
        async def frame(self, observe=True):
            self.case = "existing" if len(self.sent) < 2 else "automatic"
            return await super().frame(observe)

    rows = [response("click", "无"), banner_claim(kind="click"), response("stop", "无")]
    task, _, _ = run(tmp_path, rows, adapter=Later)
    with client_for(tmp_path) as c:
        first, second = report(c, task)
    assert first["status"] == "existing" and first["reaction"] == "unchanged"
    assert first["observed"] == second["event"] == 2
    assert second["status"] == "unknown"


def test_research_annotations_never_change_any_model_request(tmp_path, monkeypatch):
    task = play(tmp_path, "new")
    db = Store(tmp_path)
    service = Subscription(db)
    plan = db.find("plan", task["plan"])
    folder = tmp_path / "frames" / task["id"]
    images = [folder / name for name in task["review"]["frames"]]
    personal_image = folder / task["events"][-1]["vision"]["file"]
    calls = []

    async def capture(prompt, shape, images=(), *, kind, **kwargs):
        calls.append((kind, prompt, tuple(images)))
        if kind == "decision":
            return response("stop", "无").model_dump()
        return {}

    monkeypatch.setattr(service, "infer", capture)

    async def requests():
        await service.decide(task, personal_image)
        await service.analyze(task, plan, images)
        await service.group_findings(
            model_rows(task["report"]["findings"]), task["build"]
        )

    task["report"]["findings"] = [
        {
            "task": task["id"],
            "title": "提示",
            "severity": "轻微",
            "evidence": "画面",
            "inference": "可能遗漏",
            "alternative": "看错",
            "suggestion": "复核",
        }
    ]
    asyncio.run(requests())
    with client_for(tmp_path) as c:
        check = report(c, task)[0]
        path = f"/v1/reports/{task['plan']}/feedback/{task['id']}"
        data = {
            "event": 1,
            "review_id": check["review_id"],
            "achievement": "unmet",
            "causation": "no",
        }
        assert c.post(path, json=data).status_code == 200
        task["report"]["feedback_checks"] = report(c, task)
    # Even an enriched response accidentally reused as input must not leak.
    task["events"][1]["frame_record"]["private"] = "PRIVATE-REVIEW"
    task["report"]["findings"][0]["feedback_checks"] = "PRIVATE-REVIEW"
    asyncio.run(requests())
    db.db.close()
    assert [kind for kind, _, _ in calls[:3]] == ["decision", "report", "grouping"]
    assert calls[0][2] == (personal_image,)
    assert "上方出现通关提示" in calls[0][1]
    assert calls[:3] == calls[3:]
    for _, prompt, _ in calls:
        for private in (
            "frame_record",
            "evidence_point",
            "feedback_checks",
            "PRIVATE-REVIEW",
            check["review_id"],
        ):
            assert private not in prompt


@pytest.mark.parametrize(
    "failure",
    [
        "unlocated",
        "masked",
        "dynamic",
        "missing",
        "tampered",
        "corrupt",
        "missing-text",
        "moved",
        "wrong-attempt",
    ],
)
def test_review_refuses_unusable_material_without_erasing_the_players_belief(
    tmp_path, failure
):
    task = play(
        tmp_path,
        "new",
        **({"evidence_x": 0, "evidence_y": 0} if failure == "unlocated" else {}),
    )
    first, second, _ = task["events"]
    base = tmp_path / "frames" / task["id"]
    if failure == "missing":
        (base / first["after"]).unlink()
    elif failure == "tampered":
        (base / second["before"]).write_bytes((base / first["before"]).read_bytes())
    elif failure == "corrupt":
        (base / first["after"]).write_bytes(b"invalid")
        first["frame_record"]["after"]["digest"] = sha256(b"invalid").hexdigest()
    elif failure == "missing-text":
        second["feedback"]["evidence"] = None
    elif failure == "dynamic":
        second["frame_record"]["before"]["masks"] = [[190, 120, 240, 170]]
    elif failure == "moved":
        second["before"] = first["before"]
    elif failure == "masked":
        task["build"]["masks"] = [[0.35, 0.12, 0.65, 0.24]]
    elif failure == "wrong-attempt":
        second["attempt"] += 1
    db = Store(tmp_path)
    with db.tx():
        db.put("task", task)
    db.db.close()
    with client_for(tmp_path) as c:
        checks = report(c, task)
        if failure == "wrong-attempt":
            assert not checks
        else:
            assert checks[0]["status"] == "unknown"
    assert second["feedback"]["result"] == "met"
    assert second["gain"] == "小进展"


@pytest.mark.parametrize(
    "case,achievement,causation",
    [
        ("new", "met", "yes"),
        ("existing", "unknown", "unknown"),
        ("cancel", "unmet", "no"),
        ("automatic", "unknown", "no"),
        ("delayed", "met", "yes"),
    ],
)
def test_only_researchers_can_label_the_result_and_cause_in_a_report(
    tmp_path, case, achievement, causation
):
    task = play(tmp_path, case)
    path = f"/v1/reports/{task['plan']}/feedback/{task['id']}"
    with client_for(tmp_path) as c:
        got = c.get(path)
        assert got.status_code == 200
        check = got.json()[0]
        assert check["achievement"] == check["causation"] == "unknown"
        data = {
            "event": 1,
            "review_id": check["review_id"],
            "achievement": achievement,
            "causation": causation,
        }
        assert c.post(path, json={**data, "review_id": "a" * 64}).status_code == 409
        assert c.post(path, json={**data, "reaction": "changed"}).status_code == 422
        if case in ("existing", "cancel"):
            assert c.post(path, json={**data, "achievement": "met"}).status_code == 409
            assert c.post(path, json={**data, "causation": "yes"}).status_code == 409
        assert c.post(path, json=data).status_code == 200
    with client_for(tmp_path) as c:
        saved = report(c, task)[0]
        assert (saved["achievement"], saved["causation"]) == (achievement, causation)
        assert saved == c.get(path).json()[0]
        assert "feedback_checks" not in c.get("/v1/state").text
        assert c.get(path.replace(task["plan"], "wrong")).status_code == 404
        (tmp_path / "frames" / task["id"] / task["events"][0]["before"]).unlink()
        invalid = report(c, task)[0]
        assert (
            invalid["achievement"]
            == invalid["causation"]
            == invalid["status"]
            == "unknown"
        )
        assert c.post(path, json=data).status_code == 409
    db = Store(tmp_path)
    assert db.get(task["id"]) == task
    db.db.close()
