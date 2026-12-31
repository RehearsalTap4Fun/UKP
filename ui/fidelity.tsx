import { useEffect, useState } from "react";
import { api, Plan, Project, Task, visionName } from "./types";

type Metric = {
  gap: number | null;
  people: [number, number];
  split: { median: number | null };
  within: { ratio: number | null };
  adjusted: { gap: number | null; within: number | null };
  status: "明显不同" | "看不出不同" | "证据不足";
  reasons: string[];
  events?: [number, number];
};
type Result = {
  horizon: number | null;
  human: { people: number; excluded: Record<string, number> };
  sim: { people: number; excluded: Record<string, number> };
  blocked: string[];
  metrics: Record<string, Metric>;
};
const names: Record<string, [string, string]> = {
  leaving: ["离开", "玩到各时刻还剩多少人"],
  pace: ["节奏", "两次操作隔多久"],
  choice: ["选择", "各种按钮点得多还是少"],
  order: ["顺序", "先点什么后点什么"],
  breadth: ["探索广度", "用过多少种按钮"],
  unresponsive: ["疑似未响应", "点了能点的，画面没变"],
  miss: ["疑似落空", "点在不能点的地方"],
};
const reasons: Record<string, string> = {
  few_people: "不到 8 人，只能查出很大的差距",
  few_exits: "主动离开的人太少",
  missing_majority: "读不出的记录太多",
  common_controls: "双方共同点过的按钮太少",
  zero_reference: "真人彼此没有差异，没法对照",
  not_estimable: "没有足够的记录可算",
  group_overlap: "同一个人出现在两种用途里",
  empty_group: "有一边还没有可用的记录",
  different_build: "两边玩的不是同一个版本",
  unknown_build: "有记录缺少版本",
  no_horizon: "两边都没有设时长",
};
const left: Record<string, string> = {
  group: "另一种用途",
  insider: "了解游戏",
  earlier: "玩过旧版本",
  duplicate: "重复试玩",
  interrupted: "意外中断",
  invalid_time: "时间记录有误",
  steps: "因步数上限停下",
};
const amount = (key: string, v: number | null) =>
  v === null
    ? "—"
    : key === "breadth"
      ? v.toFixed(1) + " 种"
      : Math.round(v * 100) + "%";
const dropped = (side: Result["human"]) =>
  Object.entries(side.excluded)
    .map(([k, n]) => (left[k] ?? "其他原因") + " " + n)
    .join("、");

export function Fidelity({
  project,
  plans,
  tasks,
  stamp,
}: {
  project: Project;
  plans: Plan[];
  tasks: Task[];
  stamp: string;
}) {
  const open = plans
    .filter((plan) => {
      const batch = tasks.filter((t) => t.plan === plan.id);
      return (
        plan.project === project.id &&
        plan.mode === "natural" &&
        !plan.source &&
        plan.build?.version === project.version &&
        batch.some((t) => t.state === "done") &&
        batch.every((t) => ["done", "cancelled", "failed"].includes(t.state))
      );
    })
    .sort((a, b) => b.created - a.created);
  const [chosen, choose] = useState("");
  const [group, use] = useState<"tune" | "check">("tune");
  const [result, store] = useState<Result>();
  const [error, tell] = useState("");
  const plan = open.find((p) => p.id === chosen) ?? open[0];
  useEffect(() => {
    let current = true;
    store(undefined);
    tell("");
    if (plan)
      api<Result>("human/compare/" + plan.id + "?group=" + group).then(
        (r) => current && store(r),
        (e) => current && tell((e as Error).message),
      );
    return () => {
      current = false;
    };
  }, [plan?.id, group, stamp]);
  return (
    <article className="card pad fidelity">
      <h2>AI 玩家和真人差多少</h2>
      {!plan ? (
        <p>版本 {project.version} 还没有玩完的 AI 玩家可以比较。</p>
      ) : (
        <>
          <div className="fidelity-pick">
            <label>
              AI 玩家
              <select value={plan.id} onChange={(e) => choose(e.target.value)}>
                {open.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.title} · {visionName(p)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              真人
              <select
                value={group}
                onChange={(e) => use(e.target.value as "tune" | "check")}
              >
                <option value="tune">找差距</option>
                <option value="check">验收</option>
              </select>
            </label>
          </div>
          {error && <p className="danger">{error}</p>}
          {!error && !result && <p>正在比较…</p>}
          {result && (
            <>
              <p>
                真人 {result.human.people} 人，AI {result.sim.people} 人
                {result.horizon
                  ? "，只比前 " +
                    Math.round((result.horizon / 60) * 10) / 10 +
                    " 分钟"
                  : ""}
                。
                {dropped(result.human) &&
                  "真人未计入：" + dropped(result.human) + "。"}
                {dropped(result.sim) &&
                  "AI 未计入：" + dropped(result.sim) + "。"}
              </p>
              {result.blocked.length > 0 ? (
                <p>
                  现在还不能比：
                  {result.blocked.map((r) => reasons[r] ?? r).join("；")}。
                </p>
              ) : (
                Object.entries(names).map(([key, [name, about]]) => {
                  const m = result.metrics[key];
                  return (
                    <section className="fidelity-row" key={key}>
                      <div>
                        <b>{name}</b>
                        <small>{about}</small>
                      </div>
                      <b className={"verdict verdict-" + m.status}>
                        {m.status}
                      </b>
                      <span>
                        差距 {amount(key, m.gap)}
                        <small>
                          真人随机分两半，彼此也差 {amount(key, m.split.median)}
                        </small>
                      </span>
                      <small>
                        {m.status === "证据不足"
                          ? m.reasons.map((r) => reasons[r] ?? r).join("；")
                          : m.within.ratio === null
                            ? ""
                            : "AI 之间的差异是真人之间的 " +
                              m.within.ratio.toFixed(1) +
                              " 倍"}
                      </small>
                    </section>
                  );
                })
              )}
              <small>
                「看不出不同」只表示这些人里没查出来，不等于像真人。8
                人只够找出大差距。
              </small>
            </>
          )}
        </>
      )}
    </article>
  );
}
