import { createRoot } from "react-dom/client";
import { useState, useEffect, useRef } from "react";
import {
  Activity,
  ArrowUpRight,
  BarChart3,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  CircleHelp,
  ClipboardList,
  Copy,
  FileText,
  Gamepad2,
  LayoutDashboard,
  Menu,
  MessagesSquare,
  Monitor,
  MonitorPlay,
  PenLine,
  Plus,
  RotateCcw,
  Settings2,
  Signal,
  Sparkles,
  Users,
  X,
} from "lucide-react";
import {
  State,
  Task,
  Plan,
  Player,
  ApiError,
  activity,
  api,
  date,
  elsewhere,
  id,
  limitText,
  placeName,
  policyName,
  visionName,
  providerName,
  stepProgress,
  timeProgress,
} from "./types";
import { Avatar, Badge, Controls, Dialog, Empty } from "./common";
import {
  CreatePlan,
  VisionSettings,
  EditPlayer,
  EditProject,
  ParallelSettings,
  ProviderSettings,
} from "./forms";
import { Session } from "./session";
import { Reports } from "./reports";
import { HumanPlay } from "./human";
import { Relay } from "./relay";
import { DeviceSettings, invitation, JoinDialog, Login } from "./devices";
import "./style.css";

const nav = [
  ["体验工作台", LayoutDashboard],
  ["体验计划", ClipboardList],
  ["玩家档案", Users],
  ["体验报告", BarChart3],
  ["项目设置", Settings2],
  ["协作", MessagesSquare],
  ["真人试玩", MonitorPlay],
] as const;
const views = [
  "studio",
  "plans",
  "players",
  "reports",
  "settings",
  "relay",
  "human",
];
function App() {
  const [invite, join] = useState(invitation);
  const [s, store] = useState<State>();
  const [project, choose] = useState(
      localStorage.getItem("project") || "pilot",
    ),
    [view, page] = useState(
      Math.max(0, views.indexOf(location.hash.slice(1).split("/")[0])),
    );
  const [pid, planId] = useState(location.hash.slice(1).split("/")[1] || ""),
    [tid, taskId] = useState(""),
    [focus, seek] = useState(-1);
  const [individual, compare] = useState(""),
    [dialog, open] = useState("");
  const [editing, edit] = useState<Player>(),
    [copy, duplicate] = useState<Plan>();
  const [error, notify] = useState(""),
    [mobile, menu] = useState(false),
    [lost, offline] = useState(false),
    [locked, lock] = useState(false);
  const rev = useRef(0);
  const refreshing = useRef(false);
  async function refresh() {
    const r = ++rev.current;
    refreshing.current = true;
    try {
      const data = await api<State>("state");
      if (rev.current === r) {
        store(data);
        offline(false);
        lock(false);
      }
    } catch (e) {
      if (r === rev.current) {
        const refused = e instanceof ApiError && e.status === 401;
        lock(refused);
        offline(!refused);
      }
    } finally {
      if (r === rev.current) refreshing.current = false;
    }
  }
  useEffect(() => {
    const url = new URL(location.href);
    if (url.searchParams.get("launch") === "busy") {
      notify("有任务正在运行或等待处理，已打开原工作台，未重启服务。");
      url.searchParams.delete("launch");
      history.replaceState(null, "", url);
    }
    refresh();
    // A long report can take longer than a polling interval to load.
    const i = setInterval(() => {
      if (!refreshing.current) refresh();
    }, 2100);
    const sync = () => {
      const [screen, key] = location.hash.slice(1).split("/");
      page(Math.max(0, views.indexOf(screen)));
      if (key) {
        planId(key);
        compare("");
      }
    };
    window.addEventListener("hashchange", sync);
    return () => {
      clearInterval(i);
      window.removeEventListener("hashchange", sync);
    };
  }, []);
  useEffect(() => {
    if (!error) return;
    const t = setTimeout(() => notify(""), 5500);
    return () => clearTimeout(t);
  }, [error]);
  if (locked) return <Login done={refresh} />;
  if (!s)
    return (
      <div className="empty">
        <img src="/mark.svg" width={48} />
        <h2>{lost ? "正在重新连接工作台" : "载入工作台"}</h2>
      </div>
    );
  const linkProject = location.hash.includes("/")
    ? s.plans.find((x) => x.id === pid)?.project
    : undefined;
  const p =
    s.projects.find((x) => x.id === (linkProject || project)) ?? s.projects[0];
  const players = s.players.filter((x) => (x.project || "pilot") === p.id);
  const plans = s.plans.filter((x) => x.project === p.id),
    all = s.tasks.filter((x) => x.project === p.id);
  const selected =
    plans.find((x) => x.id === pid) ||
    plans.find((x) =>
      all.some((t) => t.plan === x.id && t.state === "running"),
    ) ||
    plans[0];
  const tasks = all.filter((x) => x.plan === selected?.id);
  const t =
    tasks.find((x) => x.id === tid) ||
    tasks.find((x) => x.state === "running") ||
    tasks[0];
  const { running } = activity(all);
  const machine = activity(s.tasks.filter((x) => !elsewhere(x)));
  const devices = s.devices ?? [];
  const here = s.local === false ? "工作台" : "本机";
  const finished = all.filter((v) => v.report).length;
  const navTo = (n: number) => {
    if (linkProject && project !== p.id) {
      choose(p.id);
      localStorage.setItem("project", p.id);
    }
    location.hash = views[n];
    page(n);
    menu(false);
    window.scrollTo(0, 0);
  };
  const select = (task: Task, idx = -1) => {
    taskId(task.id);
    planId(task.plan);
    seek(idx);
  };
  const jump = (task: Task, idx = -1) => {
    select(task, idx);
    navTo(0);
  };
  const review = (task?: Task) => {
    if (task) planId(task.plan);
    compare(task?.id || "");
    navTo(3);
  };
  const switchPlan = (key: string) => {
    if (location.hash.startsWith("#reports/") && key)
      history.replaceState(null, "", "#reports/" + key);
    planId(key);
    taskId("");
    seek(-1);
    compare("");
  };
  const change = (key: string) => {
    if (location.hash.includes("/"))
      history.replaceState(null, "", "#" + views[view]);
    localStorage.setItem("project", key);
    choose(key);
    switchPlan("");
    open("");
    menu(false);
  };
  const newPlan = (source?: Plan) => {
    duplicate(source);
    open("plan");
  };
  const newPlayer = (a?: Player) => {
    edit(a);
    open("player");
  };
  const close = () => open("");
  async function save(route: string, body: unknown) {
    try {
      const item = await api<{ id: string }>(route, body);
      await refresh();
      if (route.startsWith("plans")) {
        switchPlan(item.id);
        navTo(0);
      }
      if (route === "projects") change(item.id);
      close();
    } catch (e) {
      notify((e as Error).message);
    }
  }
  const control = (t: Task, v: string) => {
    if (
      v === "cancel" &&
      !confirm(
        t.runner && t.state === "cancelling"
          ? "设备还没有确认取消。直接结束后，它之后传回的内容不再收录。"
          : "取消此任务？已记录的操作会保留，取消后不能恢复。",
      )
    )
      return;
    save("tasks/" + t.id + "/control", { verb: v });
  };
  const empty = (
    <Empty
      title="开启第一次体验"
      desc="选取不同的 AI 玩家，观察他们在同一款游戏中的选择。"
      on={() => newPlan()}
    />
  );
  return (
    <div className="app">
      {mobile && <div className="mobilebg" onClick={() => menu(false)} />}
      <aside className={"rail " + (mobile ? "open" : "")}>
        <a className="brand" href="#studio" onClick={() => menu(false)}>
          <img src="/mark.svg" />
          UnknownPlayer
        </a>
        <button className="project" onClick={() => open("switch")}>
          <span className="pixel">
            <Gamepad2 />
          </span>
          <div className="grow">
            <b>{p.name}</b>
            <small>{p.version}</small>
          </div>
          <ChevronDown />
        </button>
        <small className="caption">研究空间</small>
        <nav>
          {nav.map(([name, Icon], n) => (
            <button
              key={name}
              className={view === n ? "chosen" : ""}
              onClick={() => navTo(n)}
            >
              <Icon />
              {name}
              {n === 1 && running > 0 && <em>{running}</em>}
              {n === 5 && !!s.relay_waiting && <em>{s.relay_waiting}</em>}
            </button>
          ))}
        </nav>
        <div className="railfoot">
          <div className="machine">
            <div>
              <Monitor />
              <b>{here}执行端</b>
              <i className={"dot " + (lost ? "blocked" : "running")} />
            </div>
            <p>
              {lost
                ? "连接中断"
                : s.max_parallel
                  ? `运行 ${machine.running} / ${s.max_parallel} 人 · 排队 ${machine.queued} 人`
                  : "串行运行 · Web 浏览器"}
            </p>
            {devices.length > 0 && (
              <p>
                其他设备 {devices.filter((d) => d.online).length} /{" "}
                {devices.length} 在线
              </p>
            )}
          </div>
          <button onClick={() => open("account")} className="identity">
            <span>
              <Sparkles />
            </span>
            <div>
              <b>{providerName(s)} 订阅</b>
              <small>{s.subscription}</small>
            </div>
            <ChevronRight />
          </button>
        </div>
      </aside>
      <div className="workspace">
        <header className="top">
          <div className="row">
            <button
              className="burger icon"
              aria-label="打开菜单"
              onClick={() => menu(true)}
            >
              <Menu />
            </button>
            <span className="muted">项目空间</span>
            <ChevronRight size={14} />
            <b>{p.name}</b>
          </div>
          <div className="row">
            <button className="topStatus" onClick={() => open("account")}>
              <Signal />
              {here}
              {lost ? "连接中断" : "在线"}
            </button>
            <span className="divider" />
            <button
              className="icon"
              onClick={() => open("help")}
              title="使用说明"
            >
              <CircleHelp />
            </button>
            <div className="profile">UP</div>
          </div>
        </header>
        <main>
          <div className="headline">
            <h1>{nav[view][0]}</h1>
            <div className="buttons">
              {view === 3 && plans.length > 0 && (
                <select
                  className="planselect"
                  value={selected.id}
                  onChange={(e) => switchPlan(e.target.value)}
                >
                  {plans.map((v) => (
                    <option value={v.id} key={v.id}>
                      {v.title}
                    </option>
                  ))}
                </select>
              )}
              {view === 2 ? (
                <button className="primary" onClick={() => newPlayer()}>
                  <Plus />
                  创建玩家
                </button>
              ) : view === 4 ? (
                <button className="primary" onClick={() => open("new")}>
                  <Plus />
                  新建项目
                </button>
              ) : view >= 5 ? null : (
                <button className="primary" onClick={() => newPlan()}>
                  <Plus />
                  新建计划
                </button>
              )}
            </div>
          </div>
          {lost && (
            <aside className="notice warn">
              工作台服务暂时不可用。以下为上一次同步的记录。
            </aside>
          )}
          {view === 0 && (
            <>
              <div className="stats">
                {[
                  [ClipboardList, "体验计划", plans.length, 1],
                  [Users, "AI 玩家", players.length, 2],
                  [Activity, "运行中", running, 1],
                  [FileText, "个人报告", finished, 3],
                ].map(([Icon, title, n, i], k) => {
                  const Ic = Icon as typeof Users;
                  return (
                    <button
                      key={k}
                      onClick={() => navTo(Number(i))}
                      className={"stat card c" + k}
                    >
                      <span>
                        <Ic />
                      </span>
                      <div>
                        <small>{String(title)}</small>
                        <strong>{String(n)}</strong>
                      </div>
                      <ChevronRight />
                    </button>
                  );
                })}
              </div>
              {t ? (
                <Session
                  key={t.id + ":" + focus}
                  task={t}
                  place={placeName(t, devices)}
                  plan={selected}
                  tasks={tasks}
                  focus={focus}
                  select={select}
                  review={review}
                  control={control}
                />
              ) : (
                empty
              )}
            </>
          )}
          {view === 1 &&
            (plans.length
              ? plans.map((v) => (
                  <article className="card pad plan" key={v.id}>
                    <header>
                      <div>
                        <h2>{v.title}</h2>
                        <small>
                          {date(v.created)}　/　
                          {v.mode === "natural"
                            ? "自然游玩"
                            : "目标 · " + v.goal}
                          　/　{v.depth}　/　{policyName(v.player_policy)}　/　
                          {visionName(v)}　/
                          {v.source && "原档续玩 · "}
                          {limitText(
                            v.unlimited_time ? null : (v.minutes ?? "profile"),
                            v.steps,
                          )}
                        </small>
                      </div>
                      <div className="buttons">
                        <button className="outline" onClick={() => newPlan(v)}>
                          <Copy />
                          复用
                        </button>
                        <button
                          className="outline"
                          onClick={() => {
                            switchPlan(v.id);
                            navTo(3);
                          }}
                        >
                          <BarChart3 />
                          报告
                        </button>
                      </div>
                    </header>
                    {all
                      .filter((item) => item.plan === v.id)
                      .map((item) => (
                        <div className="personrow" key={item.id}>
                          <Avatar p={item.player} />
                          <div>
                            <b>{item.player.name}</b>
                            <small>
                              {item.player.archetype}
                              {devices.length > 0 &&
                                " · " + placeName(item, devices)}
                            </small>
                          </div>
                          <p>
                            {stepProgress(item)} · {timeProgress(item)}　
                            {item.message}
                          </p>
                          <Badge t={item} />
                          <Controls t={item} control={control} />
                          <button className="link" onClick={() => jump(item)}>
                            {item.report ? "回放" : "观察"}
                            <ArrowUpRight />
                          </button>
                        </div>
                      ))}
                  </article>
                ))
              : empty)}
          {view === 2 && (
            <div className="players">
              {players.map((a) => (
                <article className="card pad" key={a.id}>
                  <header>
                    <div className="row">
                      <Avatar p={a} size={52} />
                      <div>
                        <h2>{a.name}</h2>
                        <small>
                          {a.archetype}　v{a.version}
                        </small>
                      </div>
                    </div>
                    <button
                      className="icon"
                      title="编辑档案"
                      onClick={() => newPlayer(a)}
                    >
                      <PenLine />
                    </button>
                  </header>
                  <p>{a.motivation}</p>
                  {(
                    [
                      ["策略", a.strategy],
                      ["阅读", a.reading],
                      ["耐心", a.patience],
                    ] as const
                  ).map(([title, num]) => (
                    <div key={title} className="attr">
                      <small>{title}</small>
                      <span className="meter">
                        <i style={{ width: num + "%" }} />
                      </span>
                      <small>{num}</small>
                    </div>
                  ))}
                  <div className="split foot">
                    <small>
                      {a.session} 分钟 / 次　·　模拟 ¥{a.spend} / 月
                    </small>
                    <button
                      className="link"
                      onClick={() =>
                        newPlayer({
                          ...a,
                          id: id(),
                          version: 1,
                          name: a.name + " 副本",
                        })
                      }
                    >
                      <Copy />
                      复制
                    </button>
                  </div>
                </article>
              ))}
            </div>
          )}
          {view === 3 &&
            (selected ? (
              <Reports
                key={selected.id}
                s={s}
                refresh={refresh}
                plan={selected}
                tasks={tasks}
                active={tasks.find((v) => v.id === individual)}
                jump={jump}
                pick={review}
              />
            ) : (
              empty
            ))}
          {view === 5 && <Relay />}
          {view === 6 && (
            <HumanPlay
              project={p}
              local={s.local !== false}
              plans={s.plans}
              tasks={s.tasks}
            />
          )}
          {view === 4 && (
            <>
              <ProviderSettings s={s} refresh={refresh} />
              <ParallelSettings s={s} refresh={refresh} />
              <VisionSettings s={s} refresh={refresh} />
              <DeviceSettings s={s} refresh={refresh} />
              <section className="card pad">
                <header>
                  <h2>游戏项目</h2>
                  <button className="outline" onClick={() => open("edit")}>
                    <PenLine />
                    编辑设置
                  </button>
                </header>
                <dl>
                  {Object.entries({
                    游戏: p.name,
                    游戏入口: p.url,
                    版本: p.version,
                    浏览器视口: p.width + " × " + p.height,
                    数据策略: {
                      internal: "内部级 · 遮罩后外发",
                      public: "公开级 · 允许必要游戏帧和摘要",
                      private: "保密级 · 禁止外发",
                    }[p.policy],
                    支付隔离: p.safe
                      ? "已确认无真实扣款风险"
                      : "待确认，禁止启动",
                    执行端: "Web 浏览器",
                  }).map(([k, v]) => (
                    <div key={k}>
                      <dt>{k}</dt>
                      <dd>{v}</dd>
                    </div>
                  ))}
                </dl>
              </section>
              <section className="card pad">
                <header>
                  <h2>订阅服务</h2>
                  <button onClick={() => open("account")} className="outline">
                    <Settings2 />
                    检查连接
                  </button>
                </header>
                <p>
                  {s.subscription}　·　{s.model}
                </p>
                <p>额度可用时按计划继续，耗尽后暂停，不自动切换付费 API。</p>
              </section>
              <section className="card pad">
                <header>
                  <h2>近期模型请求</h2>
                  <small>当前项目 · 最近 6 条</small>
                </header>
                {!s.audits?.[p.id]?.length && (
                  <p>暂无请求记录。启用记录前的请求不追溯。</p>
                )}
                <dl>
                  {s.audits?.[p.id]?.map((row) => (
                    <div key={row.id}>
                      <dt>{date(row.time)}</dt>
                      <dd>
                        {
                          {
                            persona: "玩家描述",
                            decision: "玩家摘要与画面",
                            report: "行动记录与画面",
                            grouping: "归纳同类问题 · 发现文本",
                          }[row.kind]
                        }
                        　·　{row.frames} 帧　·　项目 v{row.revision}
                        {row.player_policy &&
                          " · " + policyName(row.player_policy)}
                        {" · " + (row.model || "模型未返回") + " · "}
                        {row.result === "ok"
                          ? "已返回"
                          : row.result === "denied"
                            ? "未发送"
                            : row.result === "started"
                              ? "等待回执"
                              : "未完成"}
                      </dd>
                    </div>
                  ))}
                </dl>
              </section>
            </>
          )}
        </main>
      </div>
      {invite && s.local !== false && (
        <JoinDialog
          s={s}
          invite={invite}
          close={() => join(undefined)}
          refresh={refresh}
        />
      )}
      {dialog === "plan" && (
        <CreatePlan
          s={{ ...s, players }}
          project={p}
          close={close}
          save={save}
          copy={copy}
        />
      )}
      {dialog === "player" && (
        <EditPlayer p={editing} project={p} close={close} save={save} />
      )}
      {(dialog === "new" || dialog === "edit") && (
        <EditProject
          p={dialog === "edit" ? p : undefined}
          close={close}
          save={save}
        />
      )}
      {dialog === "switch" && (
        <Dialog title="切换游戏项目" close={close}>
          <div className="fields">
            {s.projects.map((a) => (
              <button
                key={a.id}
                className="outline"
                onClick={() => change(a.id)}
              >
                <Gamepad2 />
                {a.name} · {a.version}
                {a.id === p.id && <CheckCircle2 />}
              </button>
            ))}
            <button className="primary" onClick={() => open("new")}>
              <Plus />
              新建项目
            </button>
          </div>
        </Dialog>
      )}
      {dialog === "account" && (
        <Dialog title="订阅连接" close={close}>
          <div className="fields">
            <h3>
              {s.subscription}　·　{providerName(s)}
            </h3>
            <p>
              {s.provider === "claude"
                ? "使用当前电脑的 Claude Code 登录，只接受 claude.ai 订阅账号。授权失效请在终端运行 claude auth login。"
                : "使用当前电脑的 Codex CLI 登录。授权失效请重新使用 ChatGPT 登录。"}
              订阅余额未知时以请求结果为准，额度恢复后只会自动继续因额度暂停的任务。可在“项目设置”更换模型来源。
            </p>
            <button
              className="outline"
              onClick={() => save("subscription", {})}
            >
              <RotateCcw />
              重新检查登录
            </button>
          </div>
        </Dialog>
      )}
      {dialog === "help" && (
        <Dialog title="使用工作台" close={close}>
          <div className="fields">
            <p>1　检查项目入口与画面授权，选择或创建 AI 玩家。</p>
            <p>
              2　新建体验计划。自然游玩隐藏研究问题，指定目标只下发目标。多名玩家独立并行体验，可在“项目设置”调整本机并发数。
            </p>
            <p>
              3　从“体验计划”观察实时游戏画面，回看每步操作前后。紫色标点表示模型选择的落点。
            </p>
            <p>
              4　打开体验报告，核对评分、反例及原始证据。所有体验均来自 AI
              模拟。
            </p>
          </div>
        </Dialog>
      )}
      {error && (
        <button role="alert" className="toast" onClick={() => notify("")}>
          {error}
          <X />
        </button>
      )}
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
