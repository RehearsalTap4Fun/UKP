import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from unknownplayer import claude
from unknownplayer.api import create_app
from unknownplayer.gateway import Subscription, Unavailable, clean_env
from unknownplayer.schema import TEMPLATES, ExecutionSettings, Plan
from unknownplayer.store import Store

SIGNED_IN = json.dumps({"loggedIn": True, "authMethod": "claude.ai"}, indent=2)


def result(**fields):
    row = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "total_cost_usd": 0.05,
        "modelUsage": {"claude-test": {}},
        **fields,
    }
    return '{"type":"system"}\n' + json.dumps(row) + "\nwarning on stderr"


def published(tmp_path, **settings):
    db = Store(tmp_path)
    db.set_settings(ExecutionSettings(provider="claude", **settings))
    db.publish(Plan(project="pilot", players=TEMPLATES[:1], title="测试"), "plan")
    return db, db.claim("one")


def use_cli(monkeypatch, replies, calls):
    async def cli(cmd, folder, input_data=b"", **kwargs):
        if cmd[1:] == ["auth", "status"]:
            return 0, SIGNED_IN
        calls.append((cmd, json.loads(input_data)))
        return replies.pop(0)

    monkeypatch.setattr("unknownplayer.gateway.execute", cli)
    monkeypatch.setattr("unknownplayer.claude.executable", lambda: "claude")


def test_request_has_no_tools_and_sends_the_frame_inline(tmp_path, monkeypatch):
    db, t = published(tmp_path)
    frame = tmp_path / "frame.png"
    frame.write_bytes(b"png")
    calls = []
    use_cli(monkeypatch, [(0, result(structured_output={"ok": 1}))], calls)
    answer = asyncio.run(
        Subscription(db).infer(
            "画面里有什么", {}, [frame], project=t["build"], kind="decision", task=t
        )
    )
    cmd, message = calls[0]
    assert answer == {"ok": 1} and t["model"] == "claude-test"
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in cmd and "--safe-mode" in cmd
    assert not any("画面里有什么" in part for part in cmd)
    kinds = [c["type"] for c in message["message"]["content"]]
    assert kinds == ["image", "text"]
    audit = db.recent_audit("pilot")[0]
    assert (audit["provider"], audit["frames"], audit["result"]) == ("claude", 1, "ok")
    assert audit["player_policy"] == t["player_policy"] == "feedback-v1"
    assert audit["model"] == t["call_model"] == "claude-test"
    assert db.spent() == 0.05


def test_missing_model_does_not_reuse_previous_decision_evidence(tmp_path, monkeypatch):
    db, t = published(tmp_path)
    replies = [
        (0, result(structured_output={})),
        (0, result(structured_output={}, modelUsage={})),
    ]
    use_cli(monkeypatch, replies, [])
    model = Subscription(db)

    async def send():
        await model.infer("x", {}, project=t["build"], kind="decision", task=t)

    asyncio.run(send())
    assert t["call_model"] == "claude-test"
    asyncio.run(send())
    assert t["call_model"] is None
    assert db.recent_audit("pilot")[0]["model"] is None


def test_spending_limit_stops_before_sending_and_restarts_when_saved(
    tmp_path, monkeypatch
):
    db, t = published(tmp_path, budget_usd=0.05)
    calls = []
    ok = (0, result(structured_output={}))
    use_cli(monkeypatch, [ok, ok], calls)
    model = Subscription(db)

    def send():
        return asyncio.run(
            model.infer("x", {}, project=t["build"], kind="decision", task=t)
        )

    send()
    with pytest.raises(Unavailable) as stop:
        send()
    assert stop.value.cause == "quota" and "上限" in str(stop.value)
    assert len(calls) == 1 and len(db.recent_audit("pilot")) == 1
    db.set_settings(ExecutionSettings(budget_usd=1))
    assert db.spent() == 0
    send()
    assert len(calls) == 2


@pytest.mark.parametrize(
    "text,cause",
    [
        ("You've hit your session limit · resets 3pm", "quota"),
        ("Not logged in · Please run /login", "auth"),
        ("API Error: Connection error.", "retry"),
        ("model not found", "blocked"),
    ],
)
def test_failures_are_classified_and_still_counted(tmp_path, monkeypatch, text, cause):
    db, t = published(tmp_path)
    failed = result(is_error=True, result=text, total_cost_usd=0.01)
    use_cli(monkeypatch, [(1, failed)], [])
    with pytest.raises(Unavailable) as error:
        asyncio.run(
            Subscription(db).infer(
                "x", {}, project=t["build"], kind="decision", task=t
            )
        )
    assert error.value.cause == cause
    assert db.spent() == 0.01


def test_only_a_subscription_login_counts():
    assert claude.signed_in(SIGNED_IN)
    assert not claude.signed_in('{"loggedIn": true, "authMethod": "api_key"}')
    assert not claude.signed_in('{"loggedIn": false}') and not claude.signed_in("")


def test_keys_that_would_bill_per_use_never_reach_the_cli(monkeypatch):
    for key in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_SESSION", "OPENAI_API_KEY"):
        monkeypatch.setenv(key, "x")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "kept")
    env = clean_env()
    assert not {"ANTHROPIC_API_KEY", "CLAUDE_CODE_SESSION", "OPENAI_API_KEY"} & set(env)
    assert env["CLAUDE_CONFIG_DIR"] == "kept"


def test_a_task_keeps_the_model_it_was_published_with(tmp_path, monkeypatch):
    db, t = published(tmp_path)
    db.set_settings(ExecutionSettings(provider="codex"))
    calls = []
    use_cli(monkeypatch, [(0, result(structured_output={}))], calls)
    asyncio.run(
        Subscription(db).infer("x", {}, project=t["build"], kind="decision", task=t)
    )
    assert t["provider"] == "claude" and len(calls) == 1


def test_settings_change_one_field_at_a_time(tmp_path, monkeypatch):
    use_cli(monkeypatch, [], [])
    with TestClient(
        create_app(tmp_path, run=False), base_url="http://127.0.0.1"
    ) as c:
        c.headers["x-workbench"] = "local"

        def save(**fields):
            return c.post("/v1/settings", json=fields)

        assert c.get("/v1/state").json()["provider"] == "codex"
        assert save(provider="claude").status_code == 200
        assert save(max_parallel=2).status_code == 200
        assert save(budget_usd=2).status_code == 200
        state = c.get("/v1/state").json()
        assert (state["provider"], state["max_parallel"], state["budget_usd"]) == (
            "claude",
            2,
            2,
        )
        assert state["subscription"] == "订阅已连接"
        assert save(provider="other").status_code == 422
        assert save(budget_usd=-1).status_code == 422
        assert save(budget_usd=None).json()["budget_usd"] is None
