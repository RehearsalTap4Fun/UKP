import asyncio
import json
import os
import secrets
import socket
import sys
import webbrowser
from contextlib import contextmanager, suppress
from pathlib import Path

import uvicorn

from .api import create_app
from .hub import create_hub_app
from .launcher import HOST, PROJECT, prepare, try_lock


class Beside(uvicorn.Server):
    """A second server in this process. The main one handles Ctrl+C for both."""

    @contextmanager
    def capture_signals(self):
        yield


def lan_socket(port):
    sock = socket.socket()
    if os.name != "nt":
        # On Windows this option would let another program share the port.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", port))
    except OSError:
        sock.close()
        raise SystemExit(f"设备接入端口 {port} 已被占用，可用 UP_LAN_PORT 更换")
    return sock


async def serve(root, port, launching, open_browser, lan=None):
    token = secrets.token_hex(24)

    def stop():
        server.should_exit = True

    app = create_app(root, restart_token=token, on_restart=stop, lan=bool(lan))
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=port, access_log=False))
    marker = root / "launcher.json"

    async def ready():
        while not server.started and not server.should_exit:
            await asyncio.sleep(0.05)
        if not server.started:
            return
        marker.write_text(
            json.dumps({"project": str(PROJECT), "port": port, "token": token}),
            encoding="utf8",
        )
        launching.close()
        if open_browser:
            webbrowser.open(f"http://{HOST}:{port}/")

    notify = asyncio.create_task(ready())
    beside = devices = None
    if lan:
        beside = Beside(
            uvicorn.Config(
                create_hub_app(app.state.hub), access_log=False, lifespan="off"
            )
        )
        devices = asyncio.create_task(beside.serve(sockets=[lan]))
        print(f"设备接入已开启，端口 {lan.getsockname()[1]}。请只在信任的网络中使用。")
    try:
        await server.serve()
    finally:
        if beside:
            beside.should_exit = True
            with suppress(Exception):
                await asyncio.wait_for(devices, 10)
        notify.cancel()
        with suppress(asyncio.CancelledError):
            await notify
        marker.unlink(missing_ok=True)


def main():
    root = Path(
        os.environ.get("UP_HOME")
        or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "UnknownPlayer"
    ).resolve()
    root.mkdir(exist_ok=True, parents=True)
    port = int(os.getenv("UP_PORT", "18737"))
    if not 1 <= port <= 65535:
        raise SystemExit("UP_PORT 应为 1 到 65535 之间的端口号")
    open_browser = "--open" in sys.argv
    with (root / "launch.lock").open("a+b") as launching:
        if not try_lock(launching):
            print("工作台正在启动，请稍候。")
            return
        with (root / "server.lock").open("a+b") as lock:
            action = prepare(
                root,
                port,
                lock,
                restart="--restart-idle" in sys.argv,
                reuse=open_browser,
            )
            if action == "start":
                lan = None
                if os.getenv("UP_LAN") == "1":
                    lan = lan_socket(int(os.getenv("UP_LAN_PORT", "18738")))
                asyncio.run(serve(root, port, launching, open_browser, lan))
                return
            if action == "busy":
                print("有任务正在运行或等待处理，已保留当前工作台。")
            if open_browser:
                suffix = "?launch=busy" if action == "busy" else ""
                webbrowser.open(f"http://{HOST}:{port}/{suffix}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
