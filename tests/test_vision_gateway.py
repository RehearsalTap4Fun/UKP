"""Only the decision image is visible to either CLI, under the current lease."""

import asyncio
import base64
import json
from hashlib import sha256
from pathlib import Path

import pytest
from test_claude import SIGNED_IN, result
from test_gaze import card
from test_runtime import action
from test_vision import plan

from unknownplayer.gateway import Subscription, Unavailable
from unknownplayer.schema import ExecutionSettings
from unknownplayer.store import Conflict, Store


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("policy", ["classic", "feedback-v1"])
def test_signed_off_only_one_personal_image_and_no_side_channels(
    tmp_path, monkeypatch, provider, policy
):
    db = Store(tmp_path)
    db.set_settings(ExecutionSettings(provider=provider))
    db.publish(plan(vision_policy="limited-v1", player_policy=policy), "case")
    t = db.claim("web", {"web", "limited-v1", "personal-feedback-v1"})
    path = tmp_path / "frames" / t["id"]
    path.mkdir(parents=True)
    image = path / "0001-view-0123456789abcdef.png"
    image.write_bytes(card())
    before = path / "0001-before.png"
    before.write_bytes(card(bg="white"))
    t["decision_view"] = {
        "file": image.name,
        "can_look": True,
        "digest": sha256(image.read_bytes()).hexdigest(),
    }
    t["skipped"] = {
        "count": 1,
        "kind": "click",
        "x": 0.1,
        "y": 0.2,
        "reason": "不可见的具体控件",
    }
    t["events"] = [
        dict(
            id="e1",
            seq=1,
            attempt=1,
            kind="click",
            x=0.2,
            y=0.5,
            changed=True,
            input_sent=True,
            outcome="observed",
            expected="进入",
            player=t["player"]["id"],
        )
    ]
    db.save(t)
    calls = []

    async def execute(cmd, folder, input_data=b"", **kw):
        if "status" in cmd:
            return 0, SIGNED_IN if provider == "claude" else "Logged in using ChatGPT"
        response = action().model_dump()
        if policy == "feedback-v1":
            response.update(
                scene="起点",
                prior_result="unknown",
                prior_evidence="",
                evidence_x=0.6,
                evidence_y=0.2,
                progress="unknown",
                memory_status="hypothesis",
                memory_revises=0,
                memory_used=0,
            )
        if provider == "claude":
            parts = json.loads(input_data)["message"]["content"]
            images = [
                base64.b64decode(p["source"]["data"])
                for p in parts
                if p["type"] == "image"
            ]
            text = parts[-1]["text"]
            shape = json.loads(cmd[cmd.index("--json-schema") + 1])
        else:
            images = [
                Path(cmd[i + 1]).read_bytes() for i, v in enumerate(cmd) if v == "-i"
            ]
            text = input_data.decode("utf8")
            shape = json.loads(
                (Path(folder) / "schema.json").read_text(encoding="utf8")
            )
            (Path(folder) / "answer.json").write_text(
                json.dumps(response), encoding="utf8"
            )
        if policy == "feedback-v1":
            assert {"evidence_x", "evidence_y"} <= set(shape["required"])
        else:
            assert "evidence_x" not in shape["properties"]
        calls.append((images, text, shape["properties"]["kind"]["enum"]))
        return 0, result(
            structured_output=response
        ) if provider == "claude" else "model: controlled"

    monkeypatch.setattr("unknownplayer.gateway.execute", execute)
    monkeypatch.setattr("unknownplayer.gateway.executable", lambda: "codex")
    monkeypatch.setattr("unknownplayer.claude.executable", lambda: "claude")
    service = Subscription(db)
    with pytest.raises(Unavailable):
        asyncio.run(service.decide(t, before))
    decision = asyncio.run(service.decide(t, image))
    if policy == "feedback-v1":
        assert (decision.evidence_x, decision.evidence_y) == (0.6, 0.2)
    # Only the hidden full frame, receipt's pixel flag, filename and private
    # rejection detail change. Even the serialized prompt must be identical.
    before.write_bytes(card(bg="#910420"))
    t["events"][0]["changed"] = False
    t["skipped"]["reason"] = "数字 7452"
    image = image.rename(path / "0001-view-a1234567890bcdef.png")
    t["decision_view"]["file"] = image.name
    db.save(t)
    asyncio.run(service.decide(t, image))
    assert calls[0] == calls[1]
    t["decision_view"]["can_look"] = False
    db.save(t)
    asyncio.run(service.decide(t, image))
    assert len(calls) == 3
    assert "look" in calls[0][2] and "look" not in calls[2][2]
    for images, prompt, _ in calls:
        assert images == [image.read_bytes()]
        assert t["vision_seed"] not in prompt and image.name not in prompt
        assert "不可见的具体控件" not in prompt and '"changed"' not in prompt
    assert [r["frames"] for r in db.recent_audit("pilot")] == [1, 1, 1]
    personal = image.read_bytes()
    image.write_bytes(before.read_bytes())
    with pytest.raises(Unavailable, match="个人视图"):
        asyncio.run(service.decide(t, image))
    image.write_bytes(personal)
    db.control(t["id"], "pause")
    with pytest.raises(Conflict):
        asyncio.run(service.decide(t, image))
    assert len(calls) == 3 and db.recent_audit("pilot")[0]["result"] == "denied"


def test_outbound_denies_changed_vision_or_another_decision_even_with_valid_lease(
    tmp_path,
):
    db = Store(tmp_path)
    db.publish(plan(vision_policy="limited-v1"), "case")
    t = db.claim("web", {"web", "limited-v1", "personal-feedback-v1"})
    t["decision_view"] = {"file": "0001-view-0123456789abcdef.png", "attempt": 1}
    db.save(t)
    for changes in (
        dict(vision_policy="full"),
        {"feedback_source": None},
        dict(decision_view={"file": "0001-view-1234567890abcdef.png"}),
    ):
        with (
            pytest.raises(Conflict),
            db.outbound(t["build"], "decision", {**t, **changes}, 1),
        ):
            pass
    with pytest.raises(Conflict), db.outbound(t["build"], "decision", t, 2):
        pass
    with db.outbound(t["build"], "decision", t, 1) as row:
        assert row["vision_policy"] == "limited-v1"
