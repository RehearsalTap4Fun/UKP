import base64
import sys
from threading import Thread

import pytest
from fastapi.testclient import TestClient
from test_devices import paired, served

from unknownplayer import relay
from unknownplayer.api import create_app
from unknownplayer.hub import Hub
from unknownplayer.relay import CENTER, HOURLY, ROUNDS, USER, Desk, Outgoing, Relay
from unknownplayer.runner import Link, Refused, save_private
from unknownplayer.store import Conflict, Store


def say(topic="报告", text="请看", **more):
    return Outgoing(topic=topic, text=text, **more)


@pytest.fixture
def mac_center(monkeypatch):
    # The paired Windows device should have a distinct name on every test host.
    monkeypatch.setattr(relay, "own_name", lambda: "Mac")


@pytest.fixture
def two(tmp_path, mac_center):
    db = Store(tmp_path / "center")
    db.put("device", dict(id="win", name="Windows", token="x", created=0))
    db.db.commit()
    return Relay(db)


def test_a_message_arrives_once_and_survives_a_restart(two):
    sent = two.send(CENTER, say(commit="abc123"))
    assert sent["to"] == "win" and sent["to_name"] == "Windows"
    assert two.send(CENTER, say(id=sent["id"])) == sent and len(two.rows) == 1
    # Unread until acknowledged, so a listener that stops midway gets it again.
    assert two.poll("win") == two.poll("win") == [sent]
    assert two.poll(CENTER) == []
    again = Relay(two.db)
    assert again.poll("win") == [sent]
    assert again.poll("win", ack=sent["seq"]) == []
    assert Relay(two.db).poll("win") == []
    # An acknowledgement can't skip messages that don't exist yet.
    again.poll("win", ack=99)
    assert again.poll("win") == [] and again.send(CENTER, say())["seq"] == 2
    assert len(again.poll("win")) == 1


def test_agents_stop_after_three_rounds_until_the_person_answers(two):
    for _ in range(ROUNDS):
        two.send(CENTER, say())
        two.send("win", say())
    with pytest.raises(Conflict, match="3 轮"):
        two.send(CENTER, say())
    two.send(CENTER, say(topic="别的事"))
    assert two.waiting() == []
    two.send(CENTER, say(to="用户", text="我们意见不一"))
    assert two.waiting() == ["报告"]
    two.send("win", say(kind="note"))
    assert two.waiting() == ["报告"]
    two.send(USER, say(to="win", text="按 Windows 的做"))
    assert two.waiting() == []
    two.send("win", say())


def test_pause_and_the_hourly_limit_hold_agents_but_never_the_person(two):
    two.send(CENTER, say())
    two.pause(True)
    assert Relay(two.db).poll("win") == []
    with pytest.raises(Conflict, match="暂停"):
        two.send("win", say())
    two.send("win", say(to="用户"))
    two.send(USER, say(to="win"))
    two.pause(False)
    assert len(two.poll("win")) == 2
    for i in range(HOURLY):
        with_room = len([m for m in two.rows if m["sender"] != USER]) < HOURLY
        if with_room:
            two.send(CENTER, say(topic=f"t{i}", kind="note"))
    with pytest.raises(Conflict, match="过多"):
        two.send(CENTER, say(topic="new", kind="note"))
    two.send(CENTER, say(to="用户"))


def test_recipients_and_names(two):
    with pytest.raises(Conflict, match="没有这个收件方"):
        two.send(CENTER, say(to="nobody"))
    with pytest.raises(Conflict, match="没有这个收件方"):
        two.send("win", say(to="windows"))
    # A computer named like the person, or like another, is told apart.
    for key, name in (("abcdef", "用户"), ("fedcba", "windows")):
        two.db.put("device", dict(id=key, name=name, token=key, created=0))
    two.db.db.commit()
    assert two.names()["abcdef"] == "用户（abcd）"
    assert two.names()["fedcba"] == "windows（fedc）"
    with pytest.raises(Conflict, match="发给谁"):
        two.send(CENTER, say())
    assert two.send(CENTER, say(to="用户"))["to"] == USER


def test_device_named_like_the_center_has_a_distinct_address(tmp_path):
    db = Store(tmp_path / "center")
    name = relay.own_name()
    db.put("device", dict(id="abcd1234", name=name, token="x", created=0))
    db.db.commit()
    channel = Relay(db)
    assert channel.send(CENTER, say(to=f"{name}（abcd）"))["to"] == "abcd1234"
    assert channel.send("abcd1234", say(to=name))["to"] == CENTER


def test_attachments_are_private_to_both_ends_and_cannot_escape(two):
    def attached(name, data=b"x"):
        return dict(name=name, data=base64.b64encode(data))

    names = ["../../evil.py", "C:\\Users\\a\\图.png", "..", "a/b\\c d.log"]
    sent = two.send(CENTER, say(files=[attached(n, b"1") for n in names]))
    kept = [f["name"] for f in sent["files"]]
    assert kept == ["1-evil.py", "2-图.png", "3-file", "4-c_d.log"]
    assert two.file("win", sent["id"], kept[1]).read_bytes() == b"1"
    for party, name in (("other", kept[0]), ("win", "../studio.sqlite")):
        with pytest.raises(Conflict):
            two.file(party, sent["id"], name)
    with pytest.raises(Conflict, match="10 MB"):
        two.send(CENTER, say(files=[attached("big", b"0" * 10_000_001)]))
    with pytest.raises(Conflict, match="无效"):
        two.send(CENTER, say(files=[dict(name="a", data="不是编码")]))


def test_only_paired_devices_reach_the_channel(tmp_path, mac_center):
    hub = Hub(Store(tmp_path / "center"))
    with served(hub) as url:
        for link in (Link(url), Link(url, "wrong")):
            with pytest.raises(Refused, match="未配对"):
                link.call("POST", "relay/poll", {})
        key, link = paired(hub, url)
        # The sender comes from the token, whatever the message claims.
        claim = dict(topic="t", text="hi", to="用户", sender=USER)
        sent = link.call("POST", "relay/send", claim)
        assert sent["sender"] == key
        with pytest.raises(Refused, match="无效"):
            link.call("POST", "relay/send", dict(topic="", text=""))
        hub.remove(key)
        with pytest.raises(Refused, match="未配对"):
            link.call("POST", "relay/poll", {})
        assert hub.relay.view()["messages"][0]["sender_name"] == "Windows"


def test_the_page_speaks_as_the_person_and_agents_cannot(tmp_path):
    app = create_app(tmp_path, run=False)
    here = {"x-workbench": "local"}
    with TestClient(app, base_url="http://127.0.0.1", headers=here) as c:

        def post(path, **data):
            return c.post("/v1/relay/" + path, json=data)

        sent = post("agent/send", topic="t", text="选哪个？", to="用户", sender=USER)
        assert sent.json()["sender"] == CENTER
        assert c.get("/v1/state").json()["relay_waiting"] == 1
        assert post("send", topic="t", text="第一个").json()["sender"] == USER
        assert c.get("/v1/state").json()["relay_waiting"] == 0
        assert len(post("agent/poll").json()["messages"]) == 1
        assert post("pause", paused=True).json()["paused"]
        assert post("agent/poll").json()["messages"] == []
        assert post("agent/other").status_code == 409
        assert post("agent/send", topic="t").status_code == 422
        assert c.get("/v1/relay/files/none/x").status_code == 409
        files = [dict(name="a.html", data=base64.b64encode(b"<script>").decode())]
        sent = post("send", topic="t", text="附件", files=files).json()
        path = f"/v1/relay/files/{sent['id']}/{sent['files'][0]['name']}"
        got = c.get(path)
        assert got.content == b"<script>"
        assert got.headers["content-type"] == "application/octet-stream"
        assert got.headers["content-disposition"].startswith("attachment")


def test_command_line_waits_for_a_message_and_runs_a_command(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(relay, "POLL_SECONDS", 0.02)
    monkeypatch.setattr(relay, "RETRY_SECONDS", 0.02)
    hub = Hub(Store(tmp_path / "center"))
    home = tmp_path / "windows"
    monkeypatch.setenv("UP_HOME", str(home))
    with served(hub) as url:
        key, link = paired(hub, url)
        (home / "runner").mkdir(parents=True)
        saved = dict(center=url, id=key, token=link.token)
        save_private(home / "runner" / "runner.json", saved)
        waiting = Thread(target=relay.main, args=(["wait"],))
        waiting.start()
        shot = dict(name="图.png", data=base64.b64encode(b"png"))
        hub.relay.send(CENTER, say(text="请复核", commit="abc", files=[shot]))
        waiting.join(10)
        assert not waiting.is_alive()
        out = capsys.readouterr().out
        assert "请复核" in out and "提交：abc" in out and "用户在你自己的会话里" in out
        path = out.split("附件：")[1].strip()
        assert open(path, "rb").read() == b"png" and str(home) in path
        assert hub.relay.poll(key) == []

        # The command gets the text on its standard input. A failure ends listening.
        hub.relay.send(CENTER, say(text="再来一次"))
        note = tmp_path / "seen.txt"
        script = "import sys;open(sys.argv[1],'wb').write(sys.stdin.buffer.read());sys.exit(3)"
        with pytest.raises(SystemExit, match="3"):
            relay.main(["listen", "--", sys.executable, "-c", script, str(note)])
        assert "再来一次" in note.read_text(encoding="utf8")

        attached = tmp_path / "log.txt"
        attached.write_text("ok")
        relay.main(["send", "做完了", "--topic", "报告", "--file", str(attached)])
        assert hub.relay.rows[-1]["sender"] == key
        assert hub.relay.rows[-1]["files"][0]["name"] == "1-log.txt"
        relay.main(["log", "--topic", "报告"])
        assert "做完了" in capsys.readouterr().out
        with pytest.raises(SystemExit, match="拒绝"):
            relay.main(["send", "x", "--topic", "t", "--to", "nobody"])


def test_command_line_waits_out_a_lost_connection(tmp_path, monkeypatch):
    monkeypatch.setattr(relay, "RETRY_SECONDS", 0)
    desk = Desk(tmp_path)
    assert desk.link.base == "/v1/relay/agent/"
    answers = [OSError(), OSError(), {"messages": []}]

    def call(*_):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(desk.link, "call", call)
    assert desk.call("poll", {}, patient=True) == {"messages": []}
    answers.append(OSError())
    with pytest.raises(SystemExit, match="连不上"):
        desk.call("send", {})


def test_other_computers_cannot_speak_for_this_agent():
    from unknownplayer.lan import HERE_ONLY

    assert "/v1/relay/agent/send".startswith(HERE_ONLY)
    assert not "/v1/relay/send".startswith(HERE_ONLY)
