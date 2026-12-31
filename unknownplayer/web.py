"""A browser is an execution target, not a source of hidden game state."""

import io
import re
import time
from contextlib import AsyncExitStack
from urllib.parse import urlsplit

from PIL import Image, ImageChops, ImageDraw, ImageStat
from playwright.async_api import Error, async_playwright

from .gateway import Unavailable
from .vision import CAPABILITIES

PAYMENT_PATH = re.compile(
    r"/(?:payment|checkout|charge|pay|recharge)(?:/|$)", re.IGNORECASE
)
PAYMENT = re.compile(
    r"充值|收银台|支付宝|微信支付|银行卡|信用卡|人民币|真实支付|现金支付|"
    r"checkout|paypal|\b(?:RMB|CNY|USD)\b|[¥￥$€£]\s*\d|\d\s*元(?!宝)",
    re.IGNORECASE | re.ASCII,
)
PAY_VERB = re.compile(r"支付|付款|付费|下单|提交订单|结算订单|pay now", re.IGNORECASE)
GAME_CURRENCY = re.compile(
    r"金币|银币|铜币|钻石|水晶|魂晶|元宝|代币|积分|coins?|gems?", re.IGNORECASE
)
ACCOUNT = re.compile(
    r"密码|验证码|恢复码|存档码|密钥|凭证|退出登录|(?:注销|删除|重置)(?:账号|账户)|"
    r"password|\b(?:token|secret)\b",
    re.IGNORECASE | re.ASCII,
)


# What a tap landed on, in the game's own words. People and simulated players are
# described by this same code. It stays local and is never part of a model request.
TARGET = r"""e=>{
    const button=e.closest('button,a,[role=button],[role=tab],input,textarea,select,summary,label,[onclick]');
    const b=button||e;
    const says=(b.innerText||b.ariaLabel||b.title||'').replace(/\s+/g,' ').trim();
    const secret=b.matches('input,textarea') || /[\w.+-]+@[\w.-]+\.\w+|(?:\d[ -]?){11}|[A-Za-z0-9_-]{14,}/.test(says);
    return {
        // A long text belongs to a whole panel, not to the thing tapped.
        text: secret || (!button && says.length>40) ? '' : says.slice(0,40),
        role: (b.getAttribute('role')||b.tagName).toLowerCase(),
        clickable: !b.disabled && b.ariaDisabled!=='true' && (!!button || getComputedStyle(e).cursor==='pointer'),
    };
}"""


def protected_text(text):
    # Explicit payment and account signals always take priority, even for coin bundles.
    return bool(
        ACCOUNT.search(text)
        or PAYMENT.search(text)
        or (PAY_VERB.search(text) and not GAME_CURRENCY.search(text))
    )


def origin(url):
    u = urlsplit(url)
    return (u.scheme, u.hostname, u.port or (443 if u.scheme == "https" else 80))


def change(a, b, region=None):
    with Image.open(io.BytesIO(a)) as first, Image.open(io.BytesIO(b)) as last:
        if first.size != last.size:
            return 1
        if region:
            x, y = region
            center = (int(first.width * x), int(first.height * y))
            crop = (center[0] - 32, center[1] - 16, center[0] + 32, center[1] + 16)
            first, last = first.crop(crop), last.crop(crop)
        scale = (48, 36) if region else (128, 128)
        diff = ImageChops.difference(
            first.convert("RGB").resize(scale), last.convert("RGB").resize(scale)
        )
        return max(ImageStat.Stat(diff).mean) / 255


class Browser:
    capabilities = CAPABILITIES

    def __init__(self, db, t):
        self.db, self.t = db, t
        self.build = t["build"]
        self.w, self.h = self.build["width"], self.build["height"]
        self.scene = 0
        self.layout = 0
        self.scroll_regions = []
        self.redactions = []
        self.target = None
        self.state = db.root / "sessions" / (t["id"] + ".json")
        self.state.parent.mkdir(exist_ok=True)
        self.stack = AsyncExitStack()

    async def __aenter__(self):
        if self.t.get("parent") or self.t.get("events"):
            if not self.state.is_file():
                raise Unavailable("device", "原存档检查点缺失，禁止创建新存档")
            # Older in-place resumes lack the check_alias flag set by Store.inherit.
            if not self.t.get("check_alias"):
                self.t["check_alias"] = self.t["alias"] in self.state.read_text(
                    encoding="utf8"
                )
        try:
            pw = await self.stack.enter_async_context(async_playwright())
            for channel in ("chrome", "msedge", None):
                try:
                    b = await pw.chromium.launch(channel=channel, headless=True)
                    break
                except Error:
                    if channel is None:
                        raise Unavailable(
                            "device", "请安装 Chrome、Edge 或 Playwright Chromium"
                        )
            self.stack.push_async_callback(b.close)
            self.context = await b.new_context(
                viewport={"width": self.w, "height": self.h},
                locale="zh-CN",
                storage_state=self.state if self.state.exists() else None,
                accept_downloads=False,
                service_workers="block",
                permissions=[],
            )
            self.stack.push_async_callback(self.context.close)
            await self.context.route("**/*", self.guard)
            self.page = await self.context.new_page()
            self.context.on("page", lambda page: page.close())
            response = await self.page.goto(
                self.build["url"], wait_until="domcontentloaded", timeout=22000
            )
            if not response or response.status >= 400:
                raise Unavailable("device", "游戏地址暂时不可用")
            await self.page.wait_for_timeout(1400)
            return self
        except BaseException:
            await self.stack.aclose()
            raise

    async def __aexit__(self, *args):
        await self.stack.aclose()

    def restricted_url(self, url):
        return origin(url) != origin(self.build["url"]) or bool(
            PAYMENT_PATH.search(urlsplit(url).path)
        )

    async def guard(self, route):
        if self.restricted_url(route.request.url):
            await route.abort()
        else:
            await route.continue_()

    async def same_player(self):
        # The local verifier checks the generated test nickname, never forwarding it.
        for _ in range(6):
            if await self.page.evaluate(
                r"(name)=>document.body.innerText.split(/[^a-z0-9_]+/i).includes(name)",
                self.t["alias"],
            ):
                return True
            await self.page.wait_for_timeout(500)
        return False

    async def checkpoint(self):
        temp = self.state.with_suffix(".new")
        await self.context.storage_state(path=temp, indexed_db=True)
        temp.replace(self.state)

    async def frame(self, observe=True):
        if origin(self.page.url) != origin(self.build["url"]):
            raise Unavailable("policy", "游戏已跳转到外部页面")
        # DOM data stays local for privacy and input safety. No labels or
        # element coordinates are passed to the player or to region selection.
        text_boxes = await self.page.evaluate(r"""() => {
            const boxes=[];
            for (const el of document.querySelectorAll('input,textarea,pre,code,span,div,p,b,li,strong')) {
                const text=el.value || (el.childElementCount===0 ? el.textContent : '');
                const secret=el.matches('input[type=password],input[autocomplete=one-time-code],input[readonly],textarea[readonly]')
                    || /(?:存档码|验证码|密钥|凭证|手机号)\s*[:：]\s*\S+|[\w.+-]+@[\w.-]+\.\w+|(?:\d[ -]?){11}|[A-Za-z0-9_-]{14,}/i.test(text || '');
                if (secret) {
                    const b=el.getBoundingClientRect();
                    if(b.width && b.height)boxes.push([b.x,b.y,b.right,b.bottom]);
                }
            }
            return boxes;
        }""")
        # Keep the stack of fixed overlays for input safety, entirely inside the browser.
        # A transparent blocker can intercept a click without changing the bitmap.
        if observe:
            if getattr(self, "surface", None):
                try:
                    scrolls, continuous = await self.surface.evaluate(
                        "test=>[test('layout'),test()]"
                    )
                except Error:  # the page (and its JS context) was replaced
                    scrolls, continuous = None, False
                # None marks a global discontinuity. Rectangles describe only
                # inner panels that moved since the previous observed frame.
                self.scroll_regions = scrolls or []
                if scrolls is None or scrolls:
                    self.layout += 1
                if not continuous:
                    self.scene += 1
                await self.surface.dispose()
            self.surface = await self.page.evaluate_handle("""() => {
                const dialog = e=>e.matches('dialog,[role=dialog],[role=alertdialog],[aria-modal=true],[popover]');
                const overlay = e=>['fixed','sticky'].includes(getComputedStyle(e).position)
                    || dialog(e);
                const visible = ()=>[...document.querySelectorAll('*')].filter(e=>
                    overlay(e) && e.getClientRects().length && getComputedStyle(e).visibility==='visible');
                const initial = new Set(visible());
                // Every overlay still guards input at its actual hit point. A badge
                // blinking elsewhere must not reset focus or replenish looks.
                const sceneLayer = e=>{
                    if (dialog(e)) return true;
                    if (getComputedStyle(e).pointerEvents === 'none') return false;
                    const r = e.getBoundingClientRect();
                    const w = Math.max(0, Math.min(innerWidth,r.right)-Math.max(0,r.left));
                    const h = Math.max(0, Math.min(innerHeight,r.bottom)-Math.max(0,r.top));
                    // A quarter of the viewport is an experimental size heuristic.
                    return w*h >= innerWidth*innerHeight/4;
                };
                const layers = new Set([...initial].filter(sceneLayer));
                const anchor = ()=>[location.href,scrollX,scrollY,innerWidth,innerHeight];
                const start = anchor();
                let pageMoved = false;
                const scrollers = new Map();
                const onScroll = ({target})=>{
                    if (!(target instanceof Element) || target===document.scrollingElement) {
                        pageMoved = true;
                        return;
                    }
                    // Remember the container even if it scrolls back or another
                    // panel scrolls later. Keep element identities in the browser.
                    const r = target.getBoundingClientRect();
                    const box = [Math.max(0,r.left), Math.max(0,r.top),
                        Math.min(innerWidth,r.right), Math.min(innerHeight,r.bottom)];
                    if (box[0]>=box[2] || box[1]>=box[3]) return;
                    const prior = scrollers.get(target);
                    scrollers.set(target, prior ? [
                        Math.min(prior[0],box[0]), Math.min(prior[1],box[1]),
                        Math.max(prior[2],box[2]), Math.max(prior[3],box[3])
                    ] : box);
                };
                document.addEventListener('scroll', onScroll, true);
                // What each button was when the player saw it, and which button was on top
                // where. Animation behind or over a button doesn't make it another one.
                const describe = e=>{
                    const says = (e.innerText || '').replace(/\\s+/g,' ').trim(), name = e.ariaLabel || '';
                    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
                    return (says || name) && r.width && {box: [r.left,r.top,r.right,r.bottom],
                        look: JSON.stringify([says, name, e.id, e.href, e.value, {...e.dataset},
                            s.backgroundColor, !!e.disabled, e.ariaDisabled, e.ariaSelected,
                            e.ariaPressed, e.ariaChecked, e.ariaExpanded])};
                };
                const buttons = 'button,a,[role=button],[role=tab]';
                const onTop = (x,y)=>document.elementFromPoint(x,y)?.closest(buttons) || null;
                const controls = new Map([...document.querySelectorAll(buttons)].map(e=>[e,describe(e)]));
                const step = 8, columns = Math.ceil(innerWidth/step), top = [];
                if (controls.size) for (let y=0; y<innerHeight; y+=step)
                    for (let x=0; x<innerWidth; x+=step) top.push(onTop(x,y));
                // The tapped point isn't known yet, so every sample around it must agree.
                const seenOnTop = (e,x,y)=>[0,1].every(dy=>[0,1].every(dx=>
                    top[(Math.floor(y/step)+dy)*columns+Math.floor(x/step)+dx]===e));
                return point=>{
                    const aligned = anchor().every((value,i)=>value===start[i]);
                    if (point==='layout') {
                        document.removeEventListener('scroll', onScroll, true);
                        return aligned && !pageMoved ? [...scrollers.values()] : null;
                    }
                    if (!aligned) return false;
                    if (point?.same) {
                        const e = onTop(...point.same);
                        const was = controls.get(e), now = was && describe(e);
                        return !!now && seenOnTop(e, ...point.same) && was.look===now.look &&
                            was.box.every((v,i)=>Math.abs(v-now.box[i])<=4);
                    }
                    if (point) {
                        const target = document.elementFromPoint(...point);
                        if (pageMoved || !target || !document.hasFocus()) return false;
                        // A log elsewhere may advance while the model thinks.
                        // An identical button in a scrolled list may now be a different row.
                        const [x,y] = point;
                        for (const [panel,[left,top,right,bottom]] of scrollers) {
                            if (panel.contains(target)) return false;
                            // A redraw may replace or move the original container.
                            // Only protect its former hit area in that case.
                            if (left<=x && x<right && top<=y && y<bottom) {
                                const r = panel.getBoundingClientRect();
                                if (!panel.isConnected || x<r.left || x>=r.right ||
                                    y<r.top || y>=r.bottom) return false;
                            }
                        }
                        return document.elementsFromPoint(...point).every(hit=>{
                            // A click-through wrapper can still have interactive
                            // children. It won't itself appear in elementsFromPoint.
                            for (let e=hit; e; e=e.parentElement) {
                                if (overlay(e) && !initial.has(e)) return false;
                            }
                            return true;
                        });
                    }
                    const current = visible().filter(sceneLayer);
                    return layers.size===current.length && current.every(e=>layers.has(e));
                };
            }""")
        image = await self.page.screenshot(type="png", timeout=7000, caret="hide")
        boxes = text_boxes + [
            [left * self.w, top * self.h, right * self.w, bottom * self.h]
            for left, top, right, bottom in self.build["masks"]
        ]
        if observe:
            self.redactions = boxes
        if not boxes:
            return image
        with Image.open(io.BytesIO(image)) as im:
            draw = ImageDraw.Draw(im)
            for rect in boxes:
                draw.rectangle(rect, fill="#263340")
            data = io.BytesIO()
            im.save(data, format="PNG")
            return data.getvalue()

    async def fresh(self, old, action):
        new = await self.frame(observe=False)
        # A wait sends no input. A transition is precisely what we want to observe.
        if action.kind in ("wait", "look"):
            return True
        if action.kind in ("click", "drag", "nickname", "scroll"):
            try:
                points = [self.coords(action.x, action.y)]
                if action.kind == "drag":
                    points.append(self.coords(action.end_x, action.end_y))
                if not await self.surface.evaluate(
                    "(test,points)=>points.every(test)", points
                ):
                    return False
            except Error:
                return False
        if change(old, new) >= 0.105:
            return False
        if (
            action.kind in ("click", "nickname", "drag")
            and change(old, new, (action.x, action.y)) >= 0.125
        ):
            # A person still taps a room while a fight goes on inside it.
            return action.kind == "click" and await self.same_control(action)
        return (
            action.kind != "drag"
            or change(old, new, (action.end_x, action.end_y)) < 0.125
        )

    async def same_control(self, action):
        """The pixels moved. Is the button under the tap still the one that was seen?"""
        try:
            return await self.surface.evaluate(
                "(test,same)=>test({same})", self.coords(action.x, action.y)
            )
        except Error:
            return False

    def coords(self, x, y):
        return min(round(self.w * x), self.w - 1), min(round(self.h * y), self.h - 1)

    async def check(self, a):
        self.target = None
        if a.kind in {"stop", "wait", "abandon", "complete", "look"}:
            return
        if protected_text(a.label):
            raise Unavailable("policy", "涉及支付或账号安全")
        for x, y in [(a.x, a.y)] + ([(a.end_x, a.end_y)] if a.kind == "drag" else []):
            px, py = self.coords(x, y)
            if any(
                left <= x <= right and top <= y <= bottom
                for left, top, right, bottom in self.build["masks"]
            ) or any(
                int(left) <= px <= int(right) and int(top) <= py <= int(bottom)
                for left, top, right, bottom in self.redactions
            ):
                raise Unavailable("policy", "不能在遮罩区域操作")
            if a.kind == "scroll":
                return
            el = await self.page.evaluate(
                """([x,y])=>{
                const e=document.elementFromPoint(x,y);
                if(!e) return null;
                const b=e.closest('button,a,[role=button],input,textarea,iframe')||e;
                return {text:(b.innerText||'').slice(0,150)+' '+(b.ariaLabel||'')+' '+(b.placeholder||''),
                        blocked:b.matches('iframe,input[type=password],input[type=file],input[type=tel],input[autocomplete=one-time-code],a[download]'),
                        href:b.matches('a[href]') ? new URL(b.getAttribute('href'),location.href).href : '',
                        nickname:b.matches('input:not([type]),input[type=text],textarea')&&!b.readOnly};
            }""",
                self.coords(x, y),
            )
            if (
                not el
                or el["blocked"]
                or (el["href"] and self.restricted_url(el["href"]))
                or protected_text(el["text"])
            ):
                raise Unavailable("policy", "受保护控件或站外操作")
            if a.kind == "nickname" and not el["nickname"]:
                raise Unavailable("device", "未命中可用的昵称框")
        self.target = await self.page.evaluate(
            "([x,y])=>{const e=document.elementFromPoint(x,y);return e&&("
            + TARGET
            + ")(e)}",
            self.coords(a.x, a.y),
        )

    async def send(self, a):
        mouse = self.page.mouse
        point = self.coords(a.x, a.y)
        if a.kind in ("nickname", "click"):
            await mouse.click(*point)
            if a.kind == "nickname":
                await self.page.keyboard.press("Control+A")
                await self.page.keyboard.insert_text(self.t["alias"])
        elif a.kind == "drag":
            await mouse.move(*point)
            await mouse.down()
            await mouse.move(*self.coords(a.end_x, a.end_y), steps=18)
            await mouse.up()
        elif a.kind == "scroll":
            await mouse.move(*point)
            await mouse.wheel(0, (a.y - a.end_y) * self.h)
        settling = time.monotonic()
        await self.page.wait_for_timeout(1800 if a.kind == "wait" else 900)
        return round((time.monotonic() - settling) * 1000)
