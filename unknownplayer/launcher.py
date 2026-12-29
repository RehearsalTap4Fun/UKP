"""Serialize local launches and hand off the single worker only when idle."""

import json
import os
import socket
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"


def try_lock(file):
    file.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def listening(port):
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex((HOST, port)) == 0


def request(port, token=None):
    # Connect directly to loopback, with no system proxy or redirects.
    conn = HTTPConnection(HOST, port, timeout=5)
    try:
        if token:
            conn.request(
                "POST",
                "/v1/launcher/restart",
                headers={"X-Workbench": "local", "X-Launcher": token},
            )
        else:
            conn.request("GET", "/v1/health")
        response = conn.getresponse()
        if response.status != 200:
            raise SystemExit("工作台未接受启动请求，原服务保持不变。")
        return json.loads(response.read(2048))
    except (ValueError, OSError, HTTPException) as exc:
        raise SystemExit("无法确认工作台状态，请稍后重试。") from exc
    finally:
        conn.close()


def prepare(root, port, lock, *, restart, reuse):
    """Return with server.lock held only for 'start'. Never take over a foreign port."""
    if try_lock(lock):
        if listening(port):
            raise SystemExit(f"端口 {port} 已被其他服务占用，未关闭任何进程。")
        return "start"

    if not (restart or reuse):
        raise SystemExit("同一数据目录已有工作台运行")
    marker = root / "launcher.json"
    if marker.exists():
        try:
            owner = json.loads(marker.read_text(encoding="utf8"))
            if owner["port"] != port or Path(owner["project"]) != PROJECT:
                raise SystemExit("此数据目录正由其他端口或工程使用，未重启。")
            token = owner["token"]
            if not isinstance(token, str) or not token:
                raise ValueError()
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise SystemExit("无法核实工作台实例，未重启。") from exc
    else:
        token = None

    if request(port) != {"app": "UnknownPlayer"}:
        raise SystemExit("端口上的服务不是 UnknownPlayer，未重启。")
    if not restart:
        return "reuse"

    if token:
        result = request(port, token)
        if result == {"status": "busy"}:
            return "busy"
        if result != {"status": "stopping"}:
            raise SystemExit("未收到有效退出回执，未启动第二个工作台。")
    else:
        from .legacy import stop_legacy

        if not stop_legacy(root, port):
            return "busy"

    # Both the listening socket and the database owner must be gone.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if try_lock(lock):
            if listening(port):
                raise SystemExit(f"端口 {port} 已被其他服务占用，未继续启动。")
            return "start"
        time.sleep(0.1)
    raise SystemExit("旧工作台尚未退出，未强制结束进程。请稍后重试。")
