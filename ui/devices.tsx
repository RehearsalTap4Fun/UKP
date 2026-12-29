import { FormEvent, useState } from "react";
import { Check, LoaderCircle, Plus, Trash2 } from "lucide-react";
import { Dialog } from "./common";
import { api, date, Device, State } from "./types";

export function Login({ done }: { done: () => Promise<void> }) {
  const [busy, load] = useState(false);
  const [error, notify] = useState("");
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const password = new FormData(e.currentTarget).get("password");
    load(true);
    notify("");
    try {
      await api("login", { password });
      await done();
    } catch (e) {
      notify((e as Error).message);
    } finally {
      load(false);
    }
  }
  return (
    <form className="empty login" onSubmit={submit}>
      <img src="/mark.svg" width={48} alt="" />
      <h2>进入工作台</h2>
      <p>口令在工作台所在电脑的「项目设置」里设置。</p>
      <input
        name="password"
        type="password"
        aria-label="访问口令"
        placeholder="访问口令"
        autoComplete="current-password"
        required
        autoFocus
      />
      <button className="primary" disabled={busy}>
        {busy && <LoaderCircle className="spin" />}
        进入
      </button>
      <p className="danger" role="alert">
        {error}
      </p>
    </form>
  );
}

function usage(d: Partial<Device>) {
  const money =
    d.provider === "claude"
      ? ` · 已用约 $${(d.spent_usd ?? 0).toFixed(2)}` +
        (d.budget_usd ? " / $" + d.budget_usd : "，订阅模式")
      : "";
  return (
    `运行 ${d.running ?? 0} / ${d.max_parallel ?? 1} 人 · ` +
    (d.provider === "claude" ? "Claude " : "Codex ") +
    d.subscription +
    money
  );
}

const describe = (d: Device) =>
  d.online
    ? usage(d)
    : d.last_seen
      ? "上次连接 " + date(d.last_seen)
      : "尚未连接";

/** The workbench installed on whichever computer this page is open on. */
const OWN = "http://127.0.0.1:18737/";

export type Invitation = { center: string; code: string };
export function invitation(): Invitation | undefined {
  const [name, query] = location.hash.slice(1).split("?");
  if (name !== "join" || !query) return;
  // The code works once. Keep it out of the address bar and history.
  history.replaceState(null, "", "#settings");
  const data = new URLSearchParams(query);
  const center = data.get("center") ?? "";
  return /^https?:\/\//.test(center)
    ? { center, code: data.get("code") ?? "" }
    : undefined;
}

export function JoinDialog({
  s,
  invite,
  close,
  refresh,
}: {
  s: State;
  invite: Invitation;
  close: () => void;
  refresh: () => Promise<void>;
}) {
  const [busy, load] = useState(false);
  const [error, notify] = useState("");
  const [provider, choose] = useState(s.provider ?? "codex");
  const [capped, cap] = useState(true);
  const [budget, limit] = useState("5");
  const joined = s.membership?.joined;
  async function submit(e: FormEvent) {
    e.preventDefault();
    load(true);
    notify("");
    try {
      await api("membership/join", {
        ...invite,
        provider,
        budget_usd: provider === "claude" && capped ? Number(budget) : null,
      });
      await refresh();
      close();
    } catch (error) {
      notify((error as Error).message);
    } finally {
      load(false);
    }
  }
  return (
    <Dialog title="加入公共工作台" close={close}>
      <form onSubmit={submit}>
        <div className="fields">
          <p>
            让这台电脑执行 <b>{invite.center}</b>{" "}
            派来的体验任务。只加入你认识的工作台。
          </p>
          <label>
            使用的模型
            <select
              value={provider}
              onChange={(e) => choose(e.target.value as "codex" | "claude")}
            >
              <option value="codex">Codex</option>
              <option value="claude">Claude</option>
            </select>
            <small>使用这台电脑的登录，消耗它的额度。</small>
          </label>
          {provider === "claude" && (
            <label>
              花费控制
              <select
                value={capped ? "capped" : "subscription"}
                onChange={(e) => cap(e.target.value === "capped")}
              >
                <option value="subscription">订阅模式（不限花费）</option>
                <option value="capped">设花费上限</option>
              </select>
              {!capped && <small>用到这台电脑的订阅额度耗尽为止。</small>}
            </label>
          )}
          {provider === "claude" && capped && (
            <label>
              上限（美元）
              <input
                type="number"
                min="0.1"
                max="1000"
                step="0.1"
                required
                value={budget}
                onChange={(e) => limit(e.target.value)}
              />
            </label>
          )}
          <small>
            加入后保持这台电脑的工作台开着即可，重启后会自动连接。体验记录和截图会传到公共工作台。
          </small>
          {joined && (
            <p className="danger">
              这台电脑已加入 {s.membership?.center}，请先在项目设置里退出。
            </p>
          )}
          <p className="danger" role="alert" hidden={!error}>
            {error}
          </p>
        </div>
        <footer>
          <button type="button" className="outline" onClick={close}>
            取消
          </button>
          <button className="primary" disabled={busy || joined}>
            {busy ? <LoaderCircle className="spin" /> : <Check />}
            确认加入
          </button>
        </footer>
      </form>
    </Dialog>
  );
}

export function DeviceSettings({
  s,
  refresh,
}: {
  s: State;
  refresh: () => Promise<void>;
}) {
  const [busy, load] = useState(false);
  const [result, notify] = useState("");
  const [password, type] = useState("");
  const [waiting, show] = useState(false);
  const [known, remember] = useState<string[]>([]);
  if (!s.lan) return null;
  const { lan } = s;
  const devices = s.devices ?? [];
  const here = s.local !== false;
  const joined = devices.find((d) => waiting && !known.includes(d.id));

  async function send<T>(route: string, change: object, message = "") {
    load(true);
    notify("");
    try {
      const answer = await api<T>(route, change);
      await refresh();
      notify(message);
      return answer;
    } catch (error) {
      notify((error as Error).message);
    } finally {
      load(false);
    }
  }
  async function join() {
    remember(devices.map((d) => d.id));
    // Opened before waiting, or the browser would treat it as a pop-up.
    const tab = window.open("", "_blank");
    const answer = await send<{ code: string }>("devices/code", {});
    if (!answer) return tab?.close();
    const query = new URLSearchParams({
      center: location.origin,
      code: answer.code,
    });
    show(true);
    (tab ?? window).location.href = OWN + "#join?" + query;
  }
  const seat = s.membership;
  return (
    <section className="card pad parallel-settings">
      <header>
        <h2>局域网与其他设备</h2>
        <small>
          {lan.open ? (lan.address ?? "已开启，未找到局域网地址") : "未开启"}
        </small>
      </header>
      {here && (
        <>
          <div className="row">
            <label htmlFor="lan">局域网接入</label>
            <select
              id="lan"
              value={lan.open ? "on" : "off"}
              disabled={busy}
              onChange={(e) => send("lan", { open: e.target.value === "on" })}
            >
              <option value="off">关闭</option>
              <option value="on">开启</option>
            </select>
            <small role="status">{result || lan.error}</small>
          </div>
          <small>
            开启后，其他电脑可以凭口令用浏览器打开工作台，也可以加入进来执行任务。传输未加密，只在信任的网络中使用。
          </small>
          <form
            className="row"
            onSubmit={async (e) => {
              e.preventDefault();
              await send(
                "lan",
                { password },
                "口令已保存，其他浏览器需重新进入",
              );
              type("");
            }}
          >
            <label htmlFor="access">
              {lan.password ? "更换访问口令" : "设置访问口令"}
            </label>
            <input
              id="access"
              type="password"
              minLength={8}
              maxLength={200}
              required
              placeholder="至少 8 个字符"
              autoComplete="new-password"
              value={password}
              onChange={(e) => type(e.target.value)}
            />
            <button className="outline" disabled={busy}>
              保存口令
            </button>
          </form>
          {lan.open && !lan.password && (
            <small>还没有口令，其他电脑暂时进不来。</small>
          )}
        </>
      )}
      {!here && (
        <small role="status">
          {result || "局域网开关和口令只能在工作台所在的电脑上更改。"}
        </small>
      )}
      {devices.map((d) => (
        <div className="personrow device" key={d.id}>
          <i className={"dot " + (d.online ? "running" : "blocked")} />
          <div>
            <b>{d.name}</b>
            <small>{d.online ? "在线" : "离线"}</small>
          </div>
          <p>{describe(d)}</p>
          <button
            className="icon danger"
            title={"移除" + d.name}
            disabled={busy}
            onClick={() => {
              if (
                confirm(
                  `移除${d.name}？它正在执行的任务会取消，已传回的记录保留。`,
                )
              )
                send(`devices/${d.id}/remove`, {});
            }}
          >
            <Trash2 size={14} />
          </button>
        </div>
      ))}
      {here && lan.open && lan.password && (
        <small>
          添加设备：在另一台电脑的浏览器打开 {lan.address}
          ，输入口令，再到这个位置点「让这台电脑加入」。
        </small>
      )}
      {!here && (
        <>
          <div className="row">
            <button className="primary" disabled={busy} onClick={join}>
              <Plus />
              让这台电脑加入
            </button>
            <small role="status">
              {joined
                ? joined.name + "已加入。"
                : waiting && "请在新打开的页面确认加入。"}
            </small>
          </div>
          <small>
            会打开这台电脑自己的工作台来确认。如果新页面打不开，请先更新并启动这台电脑上的
            UnknownPlayer（Windows 双击 Start.cmd），再点一次。
          </small>
        </>
      )}
      {here && seat && (seat.joined || seat.error) && (
        <div className="personrow device">
          <i className={"dot " + (seat.connected ? "running" : "blocked")} />
          <div>
            <b>本机已加入</b>
            <small>{seat.connected ? "已连接" : "未连接"}</small>
          </div>
          <p>
            {seat.center} · {seat.error || usage(seat)}
          </p>
          {seat.joined && (
            <button
              className="outline small"
              disabled={busy}
              onClick={() => {
                if (confirm("退出这个工作台？正在为它执行的任务会取消。"))
                  send("membership/leave", {});
              }}
            >
              退出
            </button>
          )}
        </div>
      )}
    </section>
  );
}
