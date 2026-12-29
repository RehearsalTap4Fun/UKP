import asyncio
import json
import os
from pathlib import Path

import pytest

from unknownplayer.gateway import Subscription
from unknownplayer.schema import Persona, Plan, Project
from unknownplayer.store import Conflict, Store


def test_personas_and_device_capabilities_are_scoped(tmp_path):
    db = Store(tmp_path)
    p = db.set_project(
        Project(
            name="第二个项目",
            url="http://localhost",
            version="2",
            policy="public",
            safe=True,
        )
    )
    saved = db.set_player(
        Persona(**{**db.all("player")[0], "id": "new", "project": p["id"]})
    )
    with pytest.raises(Conflict):
        db.publish(
            Plan(project="pilot", players=[saved], title="不允许跨项目"), "wrong"
        )
    with pytest.raises(Conflict):
        db.set_player(Persona(**{**saved, "project": "pilot"}))
    db.publish(Plan(project=p["id"], players=[saved], title="仅浏览器"), "ok")
    assert db.claim("phone", capabilities={"android"}) is None
    t = db.claim("host", capabilities={"web"})
    assert t["device"] == "host" and t["required"] == ["web"]


def test_policy_rechecked_after_waiting_and_audit_is_minimal(tmp_path, monkeypatch):
    db = Store(tmp_path)
    main = db.projects()[0]
    model = Subscription(db)
    calls = []

    async def run_cli(cmd, folder, *args, **kwargs):
        if "status" in cmd:
            return 0, "Logged in using ChatGPT"
        calls.append(cmd)
        (Path(folder) / "answer.json").write_text('{"mood": "good"}')
        return 0, ""

    monkeypatch.setattr("unknownplayer.gateway.execute", run_cli)
    monkeypatch.setattr("unknownplayer.gateway.executable", lambda: "codex")

    async def send():
        return await model.infer("用户输入的隐私内容", {}, project=main, kind="persona")

    async def check():
        assert await send() == {"mood": "good"}
        async with model.gate:
            pending = asyncio.create_task(send())
            await asyncio.sleep(0)
            db.set_project(Project(**{**main, "policy": "private"}))
        with pytest.raises(Conflict):
            await pending

    asyncio.run(check())
    assert len(calls) == 1
    rows = db.recent_audit("pilot")
    assert [r["result"] for r in rows] == ["denied", "ok"]
    assert rows[1]["kind"] == "persona" and rows[1]["revision"] == 1
    assert "隐私" not in json.dumps(rows, ensure_ascii=False)
    assert not db.recent_audit("other")


@pytest.mark.skipif(os.name != "nt", reason="Windows desktop launcher")
def test_desktop_codex_when_starting_from_explorer(tmp_path, monkeypatch):
    from unknownplayer.gateway import executable

    binary = tmp_path / "OpenAI" / "Codex" / "bin" / "desktop-build" / "codex.exe"
    binary.parent.mkdir(parents=True)
    binary.touch()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr("unknownplayer.gateway.shutil.which", lambda _name: None)
    assert Path(executable()) == binary
