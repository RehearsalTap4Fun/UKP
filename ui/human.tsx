import { FormEvent, useEffect, useState } from "react";
import { MonitorPlay, Trash2 } from "lucide-react";
import { Fidelity } from "./fidelity";
import { api, date, duration, Plan, Project, Task } from "./types";

type Human = {
  id: string;
  project: string;
  person: string;
  group: "tune" | "check";
  insider: boolean;
  version: string;
  state: "opening" | "playing" | "done" | "error";
  end: "left" | "limit" | "error" | null;
  started: number;
  seconds: number;
  count: number;
  why: string;
  detail?: string;
};
const ends = { left: "自己离开", limit: "玩满时长", error: "意外中断" };
const NEEDED = 8;

function Why({ row, refresh }: { row: Human; refresh: () => void }) {
  const [text, write] = useState(row.why);
  const [error, tell] = useState("");
  async function save() {
    if (text === row.why) return;
    try {
      await api("human/" + row.id + "/why", { why: text });
      refresh();
    } catch (e) {
      tell((e as Error).message);
    }
  }
  return (
    <>
      <input
        aria-label="为什么停下，哪里嫌烦"
        placeholder="为什么停下，哪里嫌烦（选填）"
        maxLength={300}
        value={text}
        onChange={(e) => write(e.target.value)}
        onBlur={save}
      />
      {error && <small className="danger">{error}</small>}
    </>
  );
}

export function HumanPlay({
  project,
  local,
  plans,
  tasks,
}: {
  project: Project;
  local: boolean;
  plans: Plan[];
  tasks: Task[];
}) {
  const [rows, store] = useState<Human[]>();
  const [person, name] = useState("");
  const [insider, know] = useState(false);
  const [group, choose] = useState<"tune" | "check">("tune");
  const [minutes, limit] = useState(15);
  const [error, notify] = useState("");
  async function refresh() {
    try {
      store(await api<Human[]>("human"));
    } catch {
      // The workbench page already says when the connection is lost.
    }
  }
  useEffect(() => {
    if (!local) return;
    refresh();
    const timer = setInterval(refresh, 2000);
    return () => clearInterval(timer);
  }, [local]);
  if (!local)
    return (
      <article className="card pad">
        <p>
          真人试玩会在电脑上打开一个游戏窗口，请在那台电脑自己的工作台里开始。
        </p>
      </article>
    );
  if (!rows) return null;
  const mine = rows.filter((r) => r.project === project.id).reverse();
  const busy = rows.some((r) => r.state === "opening" || r.state === "playing");
  const people = new Set(
    mine
      .filter(
        (r) =>
          r.state === "done" &&
          !r.insider &&
          r.group === "tune" &&
          r.version === project.version,
      )
      .map((r) => r.person),
  ).size;
  async function start(e: FormEvent) {
    e.preventDefault();
    notify("");
    try {
      await api("human", {
        project: project.id,
        person,
        insider,
        group,
        minutes,
      });
      name("");
      await refresh();
    } catch (e) {
      notify((e as Error).message);
    }
  }
  async function remove(row: Human) {
    if (
      !confirm("删除「" + row.person + "」这一局的全部记录？删除后不能恢复。")
    )
      return;
    try {
      await api("human/" + row.id + "/delete", {});
      await refresh();
    } catch (e) {
      notify((e as Error).message);
    }
  }
  return (
    <>
      <article className="card pad human-start">
        <h2>请一位真人来玩</h2>
        <p>
          会打开一个和 AI
          玩家一样大小的游戏窗口。想玩什么、什么时候走，都由本人决定，关掉窗口就算离开。只关窗口，不要退出整个浏览器，否则会记成意外中断。
        </p>
        <p className="consent">
          <b>请先告诉对方会记录什么</b>
          点了哪里、点的是什么按钮、什么时候点、玩了多久。不保存画面、打的字和设备信息，不发给模型，只存在这台电脑，随时能整局删除。
        </p>
        <form onSubmit={start}>
          <label>
            代号，不要用真名
            <input
              required
              maxLength={48}
              value={person}
              onChange={(e) => name(e.target.value)}
            />
          </label>
          <label>
            最长分钟
            <input
              type="number"
              min={1}
              max={120}
              value={minutes}
              onChange={(e) => limit(Number(e.target.value))}
            />
          </label>
          <label>
            用途
            <select
              value={group}
              onChange={(e) => choose(e.target.value as "tune" | "check")}
            >
              <option value="tune">找差距</option>
              <option value="check">验收</option>
            </select>
          </label>
          <label className="tick">
            <input
              type="checkbox"
              checked={insider}
              onChange={(e) => know(e.target.checked)}
            />
            做过这个游戏，或看过它的报告
          </label>
          <button className="primary" disabled={busy}>
            <MonitorPlay />
            {busy ? "有人正在玩" : "打开游戏窗口"}
          </button>
        </form>
        {error && <p className="danger">{error}</p>}
      </article>
      <article className="card pad">
        <h2>
          真人记录　{people} / {NEEDED}
        </h2>
        <p>
          版本 {project.version}{" "}
          用来找差距的人数，每人只算一次，了解游戏的人不计入。满 {NEEDED}{" "}
          人可以找出 AI 玩家和真人的大差距，要证明「接近真人」还得更多人。
        </p>
        {mine.length === 0 && <small>还没有真人记录。</small>}
        {mine.map((r) => (
          <section className="human-row" key={r.id}>
            <div>
              <b>{r.person}</b>
              <small>
                {date(r.started)} · {r.version} ·{" "}
                {r.group === "tune" ? "找差距" : "验收"}
                {r.insider ? " · 了解游戏" : ""}
              </small>
            </div>
            <span>
              {r.state === "opening"
                ? "正在打开窗口"
                : r.state === "playing"
                  ? "正在玩 · " + r.count + " 次操作"
                  : duration(r.seconds) +
                    " · " +
                    r.count +
                    " 次操作 · " +
                    (r.detail || ends[r.end ?? "error"])}
            </span>
            <Why row={r} refresh={refresh} />
            <button
              className="icon"
              title="删除这一局"
              aria-label={"删除 " + r.person + " 的记录"}
              onClick={() => remove(r)}
            >
              <Trash2 />
            </button>
          </section>
        ))}
      </article>
      <Fidelity
        project={project}
        plans={plans}
        tasks={tasks}
        stamp={mine.map((r) => r.id + r.state).join()}
      />
    </>
  );
}
