import { FormEvent, useState } from "react";
import { LoaderCircle, Plus, Trash2 } from "lucide-react";
import { api, date, Device, Project, State } from "./types";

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

const local = (url: string) => {
  try {
    const host = new URL(url).hostname;
    return host === "localhost" || host === "[::1]" || host.startsWith("127.");
  } catch {
    return false;
  }
};

function describe(d: Device) {
  if (!d.online)
    return d.last_seen ? "上次连接 " + date(d.last_seen) : "尚未连接";
  const money =
    d.provider === "claude"
      ? ` · 已用约 $${(d.spent_usd ?? 0).toFixed(2)}` +
        (d.budget_usd ? " / $" + d.budget_usd : "，不限额度")
      : "";
  return (
    `运行 ${d.running ?? 0} / ${d.max_parallel ?? 1} 人 · ` +
    (d.provider === "claude" ? "Claude " : "Codex ") +
    d.subscription +
    money
  );
}

export function DeviceSettings({
  s,
  project,
  refresh,
}: {
  s: State;
  project: Project;
  refresh: () => Promise<void>;
}) {
  const [busy, load] = useState(false);
  const [result, notify] = useState("");
  const [password, type] = useState("");
  const [code, show] = useState<{ code: string; expires: number }>();
  const [known, remember] = useState<string[]>([]);
  if (!s.lan) return null;
  const { lan } = s;
  const devices = s.devices ?? [];
  const here = s.local !== false;
  const joined = devices.find((d) => code && !known.includes(d.id));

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
  async function add() {
    const before = devices.map((d) => d.id);
    const answer = await send<{ code: string; expires: number }>(
      "devices/code",
      {},
    );
    remember(before);
    show(answer);
  }
  const command =
    `-m unknownplayer.runner --center ${lan.address ?? "<工作台地址>"} --pair ${code?.code}` +
    (local(project.url)
      ? ` --game ${project.id} <游戏在这台设备上的地址> "${project.version}"`
      : "");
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
            开启后，其他设备可以配对并执行任务，也可以凭口令用浏览器打开工作台。传输未加密，只在信任的网络中使用。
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
            <small>
              还没有口令，其他电脑的浏览器暂时进不来。设备配对不受影响。
            </small>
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
      {lan.open && (
        <div className="row">
          <button className="primary" disabled={busy} onClick={add}>
            <Plus />
            添加设备
          </button>
        </div>
      )}
      {code &&
        (joined ? (
          <p role="status">{joined.name}已接入。</p>
        ) : (
          <div className="pairing">
            <p>
              配对码 <b>{code.code}</b>，{date(code.expires)}{" "}
              前有效，只能用一次。
            </p>
            <p>
              在另一台电脑拉取相同版本的代码并安装后，到项目目录运行下面的命令，保持窗口打开：
            </p>
            <small>Windows</small>
            <code>{".venv\\Scripts\\python " + command}</code>
            <small>Mac</small>
            <code>{".venv/bin/python " + command}</code>
            <small>
              末尾加 --provider claude 或 --provider codex 选择模型，加 --budget
              5 设置 Claude 花费上限，加 --parallel 2 允许两人同时体验。
              {local(project.url) &&
                "当前游戏地址只有工作台这台电脑能打开，请把命令里的游戏地址换成那台设备能打开的。"}
            </small>
          </div>
        ))}
    </section>
  );
}
