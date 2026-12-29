import asyncio
import json
import os
import secrets
import sys
import webbrowser
from contextlib import suppress
from pathlib import Path

import uvicorn

from .api import create_app
from .launcher import HOST, PROJECT, prepare, try_lock


async def serve(root, port, launching, open_browser, lan_port):
    token = secrets.token_hex(24)

    def stop():
        server.should_exit = True

    app = create_app(
        root, restart_token=token, on_restart=stop, lan_port=lan_port
    )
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
    try:
        await server.serve()
    finally:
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
    lan_port = int(os.getenv("UP_LAN_PORT", "18738"))
    if not (1 <= port <= 65535 and 1 <= lan_port <= 65535 and port != lan_port):
        raise SystemExit("UP_PORT 和 UP_LAN_PORT 应为 1 到 65535 之间的不同端口号")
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
                asyncio.run(serve(root, port, launching, open_browser, lan_port))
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
