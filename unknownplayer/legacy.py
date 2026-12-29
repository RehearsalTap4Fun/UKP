"""One-time Windows handoff from builds without the local restart endpoint."""

import ctypes
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from .launcher import HOST, PROJECT, request
from .store import prevents_restart


def identify(root, port):
    import psutil

    listeners = [
        c.pid
        for c in psutil.net_connections(kind="tcp4")
        if c.status == psutil.CONN_LISTEN and c.laddr == (HOST, port)
    ]
    if len(listeners) != 1 or not listeners[0]:
        raise SystemExit("无法核对旧工作台的监听进程。")
    process = psutil.Process(listeners[0])
    if (
        process.username() != psutil.Process().username()
        or process.name().lower() != "python.exe"
        or process.cmdline()[1:]
        not in (["-m", "unknownplayer"], ["-m", "unknownplayer", "--open"])
        or Path(process.cwd()).resolve() != PROJECT
        or not {root / "server.lock", root / "studio.sqlite"}.issubset(
            {Path(f.path) for f in process.open_files()}
        )
        or (root / "launcher.json").exists()
    ):
        raise SystemExit("旧实例与当前工程或数据目录不匹配。")
    return process


def idle(root):
    uri = (root / "studio.sqlite").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        rows = db.execute("SELECT body FROM objects WHERE kind='task'")
        return not any(prevents_restart(json.loads(body)) for (body,) in rows)


def stop_legacy(root, port):
    if os.name != "nt":
        raise SystemExit("请先在旧工作台窗口中按 Ctrl+C 退出。")
    # The helper needs a private console so the new launcher stays attached to its own.
    result = subprocess.run(
        [sys.executable, "-m", "unknownplayer.legacy", str(root), str(port)],
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
        timeout=20,
    )
    if result.returncode == 2:
        return False
    if result.returncode:
        raise SystemExit("旧版工作台无法安全退出，未强制关闭。请先在旧窗口按 Ctrl+C。")
    return True


def request_legacy_exit(root, port):
    process = identify(root, port)
    if request(port) != {"app": "UnknownPlayer"}:
        raise SystemExit("未识别到旧工作台。")
    if not idle(root):
        return 2
    wrappers = {process.pid}
    # The Windows venv shim has the same arguments as its Python child.
    parent = process.parent()
    if (
        parent
        and parent.name().lower() == "python.exe"
        and parent.cmdline()[1:] == process.cmdline()[1:]
    ):
        wrappers.add(parent.pid)
        parent = parent.parent()
    if parent and parent.name().lower() in {"cmd.exe", "powershell.exe", "pwsh.exe"}:
        wrappers.add(parent.pid)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.FreeConsole()
    if not kernel.AttachConsole(process.pid):
        raise SystemExit("旧工作台没有独立控制台。")
    try:
        if not kernel.SetConsoleCtrlHandler(None, True):
            raise SystemExit("无法隔离控制台。")
        if process != identify(root, port) or not process.is_running():
            raise SystemExit("旧工作台实例已切换。")
        if not idle(root):
            return 2
        # Ctrl+C goes to the whole console. Reject shared terminals and never kill by PID.
        members = (ctypes.c_uint32 * 16)()
        count = kernel.GetConsoleProcessList(members, len(members))
        attached = set(members[:count])
        if (
            not 0 < count <= len(members)
            or not {process.pid, os.getpid()} <= attached
            or not attached <= wrappers | {os.getpid()}
        ):
            raise SystemExit("旧工作台与其他程序共用控制台。")
        if not kernel.GenerateConsoleCtrlEvent(0, 0):
            raise SystemExit("旧工作台未收到 Ctrl+C。")
        return 0
    finally:
        kernel.FreeConsole()


if __name__ == "__main__":
    raise SystemExit(request_legacy_exit(Path(sys.argv[1]).resolve(), int(sys.argv[2])))
