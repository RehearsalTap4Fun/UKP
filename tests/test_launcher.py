import json
import os
import socket
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from unknownplayer.api import create_app
from unknownplayer.schema import TEMPLATES, Plan
from unknownplayer.store import Store


def test_restart_requires_local_owner_and_refuses_busy_workbench(tmp_path):
    stops = []
    app = create_app(
        tmp_path,
        run=False,
        restart_token="local-instance",
        on_restart=lambda: stops.append(1),
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        path = "/v1/launcher/restart"
        client.headers.update({"X-Workbench": "local"})
        assert client.post(path).status_code == 403
        client.headers.update({"X-Launcher": "local-instance"})
        assert (
            client.post(path, headers={"Sec-Fetch-Site": "cross-site"}).status_code
            == 403
        )
        plan = {"title": "保留计划", "project": "pilot", "players": TEMPLATES[:1]}
        client.post("/v1/plans/example/publish", json=plan).raise_for_status()
        task = client.get("/v1/state").json()["tasks"][0]
        assert client.post(path).json()["status"] == "busy"
        assert stops == []
        assert client.get("/v1/state").json()["tasks"] == [task]
        operation = f"/v1/tasks/{task['id']}/control"
        client.post(operation, json={"verb": "pause"}).raise_for_status()
        assert client.post(path).json()["status"] == "stopping"
        assert stops == [1]
        assert client.post(operation, json={"verb": "resume"}).status_code == 503
        assert client.get("/v1/state").json()["tasks"][0]["state"] == "paused"


@pytest.mark.parametrize(
    "state,busy",
    [
        ("queued", True),
        ("running", True),
        ("pausing", True),
        ("cancelling", True),
        ("waiting", True),
        ("unknown", True),
        ("paused", False),
        ("blocked", False),
        ("done", False),
        ("cancelled", False),
        ("failed", False),
    ],
)
def test_restart_only_while_idle(state, busy):
    from unknownplayer.store import prevents_restart

    assert prevents_restart({"state": state}) is busy
    assert prevents_restart({"state": state, "lease": {"id": "active"}})
    assert prevents_restart({"state": state, "pending": {"id": "action"}})


def test_other_listener_is_left_alone(tmp_path):
    from unknownplayer.launcher import prepare

    with socket.socket() as other, (tmp_path / "server.lock").open("a+b") as lock:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        with pytest.raises(SystemExit, match="端口"):
            prepare(tmp_path, port, lock, restart=True, reuse=True)
        assert other.getsockname()[1] == port
        assert not (tmp_path / "studio.sqlite").exists()


def test_single_start_and_data_lock(tmp_path):
    from unknownplayer.launcher import try_lock

    path = tmp_path / "server.lock"
    with path.open("a+b") as a, path.open("a+b") as b:
        assert try_lock(a)
        assert not try_lock(b)
        a.close()
        assert try_lock(b)


@pytest.mark.skipif(os.name != "nt", reason="Windows legacy launcher")
def test_legacy_rejects_unrelated_python_listener(tmp_path):
    from unknownplayer.legacy import identify

    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        with pytest.raises(SystemExit):
            identify(tmp_path, other.getsockname()[1])


@pytest.mark.skipif(os.name != "nt", reason="Windows legacy launcher")
def test_legacy_busy_task_keeps_its_state(tmp_path):
    from unknownplayer.legacy import idle

    db = Store(tmp_path)
    db.publish(Plan(project="pilot", title="排队中", players=TEMPLATES[:1]), "queue")
    before = db.tasks()
    assert not idle(tmp_path)
    assert db.tasks() == before
    db.control(before[0]["id"], "pause")
    assert idle(tmp_path)
    db.db.close()


def test_service_handoff_preserves_paused_history(tmp_path):
    from unknownplayer.launcher import prepare

    db = Store(tmp_path)
    db.publish(Plan(project="pilot", title="历史记录", players=TEMPLATES[:1]), "old")
    task = db.control(db.tasks()[0]["id"], "pause")
    db.db.close()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = dict(os.environ, UP_HOME=str(tmp_path), UP_PORT=str(port))
    proc = subprocess.Popen(
        [sys.executable, "-m", "unknownplayer"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        for _ in range(150):
            assert proc.poll() is None
            if (tmp_path / "launcher.json").exists():
                break
            time.sleep(0.1)
        assert (tmp_path / "launcher.json").exists()
        with (tmp_path / "server.lock").open("a+b") as lock:
            with pytest.raises(SystemExit):
                prepare(tmp_path, port + 1, lock, restart=True, reuse=True)
            assert proc.poll() is None
            conn = HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/v1/health")
            assert json.loads(conn.getresponse().read()) == {"app": "UnknownPlayer"}
            conn.close()
            assert prepare(tmp_path, port, lock, restart=True, reuse=True) == "start"
            assert proc.wait(timeout=10) == 0
        assert not (tmp_path / "launcher.json").exists()
        db = Store(tmp_path)
        assert db.tasks() == [task]
        db.db.close()
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
