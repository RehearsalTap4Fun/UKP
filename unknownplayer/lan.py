"""The one port other computers may reach. Off until someone turns it on here.

Paired devices use their tokens under /v1/device/. A browser gets the usual page,
but no data until the access password is given. The workbench itself still listens on
loopback only, and a few settings can be changed from this computer alone.
"""

import asyncio
import hmac
import json
import os
import secrets
import socket
import time
from contextlib import contextmanager, suppress
from hashlib import scrypt, sha256
from http.cookies import CookieError, SimpleCookie

import uvicorn
from starlette.requests import Request
from starlette.responses import JSONResponse

from .hub import body, create_hub_app
from .store import Conflict

COOKIE = "up_access"
SESSION_SECONDS = 30 * 86400
TRIES = 5
LOCK_SECONDS = 60
MARK = b"x-up-lan"
HERE_ONLY = ("/v1/lan", "/v1/launcher", "/v1/membership", "/v1/relay/agent", "/v1/human")


def stretch(password, salt):
    return scrypt(password.encode("utf8"), salt=salt, n=2**14, r=8, p=1).hex()


class Access:
    """The password and signed browser sessions. A new password ends old sessions."""

    def __init__(self, db):
        self.db = db
        self.failures = {}

    def row(self):
        return self.db.find("settings", "lan") or {"id": "lan", "open": False}

    def update(self, **changes):
        with self.db.tx():
            self.db.put("settings", {**self.row(), **changes})

    def set_password(self, password):
        salt = secrets.token_bytes(16)
        self.update(
            salt=salt.hex(),
            password=stretch(password, salt),
            secret=secrets.token_hex(32),
        )

    def check(self, password, client):
        now = time.time()
        self.failures = {k: v for k, v in self.failures.items() if v[1] > now}
        count, _ = self.failures.get(client, (0, 0))
        if count >= TRIES:
            raise Conflict("尝试次数过多，请一分钟后再试")
        row = self.row()
        if not row.get("password"):
            raise Conflict("还没有设置访问口令，请先在工作台所在电脑的项目设置里设置")
        # Counted before the slow check, so parallel guesses can't slip past.
        self.failures[client] = (count + 1, now + LOCK_SECONDS)
        given = stretch(password, bytes.fromhex(row["salt"]))
        if not hmac.compare_digest(given, row["password"]):
            return False
        self.failures.pop(client, None)
        return True

    def sign(self, expires):
        key = self.row().get("secret", "")
        return hmac.new(key.encode(), str(expires).encode(), sha256).hexdigest()

    def ticket(self):
        expires = int(time.time()) + SESSION_SECONDS
        return f"{expires}.{self.sign(expires)}"

    def admits(self, ticket):
        expires, _, mark = ticket.partition(".")
        if not self.row().get("secret") or not expires.isascii():
            return False
        if not expires.isdigit() or int(expires) < time.time():
            return False
        return hmac.compare_digest(self.sign(int(expires)).encode(), mark.encode())


def create_lan_app(app, hub, access):
    devices = create_hub_app(hub)

    async def login(request):
        if request.method != "POST" or request.headers.get("x-workbench") != "local":
            return JSONResponse({"detail": "请求无效"}, 403)
        try:
            password = json.loads(await body(request, 2000))["password"]
            if not isinstance(password, str):
                raise ValueError()
            client = request.client.host if request.client else ""
            passed = await asyncio.to_thread(access.check, password.strip(), client)
        except Conflict as exc:
            return JSONResponse({"detail": str(exc)}, 409)
        except (ValueError, KeyError, TypeError):
            return JSONResponse({"detail": "请求无效"}, 422)
        if not passed:
            return JSONResponse({"detail": "口令不正确"}, 401)
        response = JSONResponse({"ok": True})
        response.set_cookie(
            COOKIE,
            access.ticket(),
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="strict",
        )
        return response

    def signed_in(request):
        with suppress(CookieError):
            cookie = SimpleCookie(request.headers.get("cookie", "")).get(COOKIE)
            return bool(cookie) and access.admits(cookie.value)
        return False

    async def gate(scope, receive, send):
        if scope["type"] != "http":
            return
        path = scope["path"]
        if path.startswith("/v1/device/"):
            return await devices(scope, receive, send)
        if path.startswith("/v1"):
            request = Request(scope, receive)
            refusal = None
            if path == "/v1/login":
                refusal = await login(request)
            elif not signed_in(request):
                refusal = JSONResponse({"detail": "请输入访问口令"}, 401)
            elif path.startswith(HERE_ONLY):
                refusal = JSONResponse({"detail": "请在工作台所在的电脑上操作"}, 403)
            if refusal:
                refusal.headers["Cache-Control"] = "no-store"
                return await refusal(scope, receive, send)
        # The loopback app only answers to loopback names. This gate vouches instead.
        headers = [(k, v) for k, v in scope["headers"] if k not in (b"host", MARK)]
        headers += [(b"host", b"127.0.0.1"), (MARK, b"1")]
        await app({**scope, "headers": headers}, receive, send)

    return gate


class Beside(uvicorn.Server):
    """A second server in this process. The main one handles Ctrl+C for both."""

    @contextmanager
    def capture_signals(self):
        yield


def address():
    """This computer's address on the network. Connecting UDP sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        with suppress(OSError):
            probe.connect(("10.255.255.255", 1))
            return probe.getsockname()[0]
    return None


class Lan:
    def __init__(self, db, hub, port, host="0.0.0.0"):
        self.access = Access(db)
        self.hub, self.host, self.port = hub, host, port
        self.server = self.task = None
        self.app = None
        self.error = ""

    def status(self):
        opened = self.task is not None and not self.task.done()
        host = address() if opened else None
        return dict(
            open=opened,
            error=self.error,
            address=f"http://{host}:{self.port}" if host else None,
            password=bool(self.access.row().get("password")),
        )

    async def restore(self):
        if self.access.row()["open"]:
            with suppress(Conflict):
                await self.open()

    async def open(self):
        if self.task and not self.task.done():
            return
        sock = socket.socket()
        if os.name != "nt":
            # On Windows this option would let another program share the port.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((self.host, self.port))
        except OSError:
            sock.close()
            self.error = f"端口 {self.port} 已被占用，可用 UP_LAN_PORT 更换"
            raise Conflict(self.error)
        self.error = ""
        self.port = sock.getsockname()[1]
        self.server = Beside(
            uvicorn.Config(
                create_lan_app(self.app, self.hub, self.access),
                access_log=False,
                lifespan="off",
                log_level="warning",
                timeout_graceful_shutdown=3,
            )
        )
        self.task = asyncio.create_task(self.server.serve(sockets=[sock]))
        while not self.server.started and not self.task.done():
            await asyncio.sleep(0.02)
        self.access.update(open=True)

    async def close(self, *, remember=False):
        if self.task:
            self.server.should_exit = True
            with suppress(Exception):
                await asyncio.wait_for(self.task, 10)
            self.task = None
        if remember:
            self.access.update(open=False)
