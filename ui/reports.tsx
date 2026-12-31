import { useId, useState } from "react";
import {
  ArrowUpRight,
  BarChart3,
  ChevronDown,
  ChevronRight,
  Download,
  Files,
  PlayCircle,
  Users,
} from "lucide-react";
import {
  Task,
  State,
  Plan,
  date,
  duration,
  label,
  segmentSteps,
  segmentTime,
  policyName,
  isLimited,
  visionName,
} from "./types";
import { PlayerFeedback, SegmentDetails, evidenceText } from "./evidence";
import { Avatar, Badge, Empty } from "./common";
import { ReportOverview } from "./reportOverview";
import { FeedbackReview } from "./feedbackReview";

type Jump = (t: Task, i?: number) => void;
function ReportNote({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  const [open, toggle] = useState(false);
  const id = useId();
  return (
    <div className="report-note">
      <button
        aria-expanded={open}
        aria-controls={id}
        onClick={() => toggle(!open)}
      >
        {title} <ChevronDown />
      </button>
      <p id={id} className={open ? "" : "print-only"}>
        {children}
      </p>
    </div>
  );
}
export function Reports({
  s,
  refresh,
  plan,
  tasks,
  active,
  jump,
  pick,
}: {
  s: State;
  refresh: () => Promise<void>;
  plan: Plan;
  tasks: Task[];
  active?: Task;
  jump: Jump;
  pick: (t?: Task) => void;
}) {
  const c = s.comparisons[plan.id];
  const observed =
    c.observed ??
    tasks.filter((t) => t.report && t.state === "done" && segmentSteps(t) > 0)
      .length;
  const r = active?.report;
  const [filter, by] = useState("");
  const [axis, sort] = useState("档案");
  const ordered = [...tasks].sort((a, b) =>
    axis === "时长"
      ? segmentTime(b) - segmentTime(a)
      : axis === "消费"
        ? b.player.spend - a.player.spend
        : axis === "深度"
          ? (b.report?.scores.length || 0) - (a.report?.scores.length || 0)
          : 0,
  );
  const tag = (t: Task) =>
    axis === "时长"
      ? duration(segmentTime(t))
      : axis === "消费"
        ? "模拟月预算 ¥" + t.player.spend
        : axis === "深度"
          ? (t.report?.scores.length || 0) + " 项有分值"
          : t.player.archetype;
  return (
    <>
      <section className="card reportheader">
        <div className="report-title">
          <span className="purpleTile">
            <BarChart3 />
          </span>
          <div>
            <h2>{plan.title}</h2>
            <small>
              {plan.source
                ? "原档续玩 · 本段"
                : plan.mode === "natural"
                  ? "自然游玩"
                  : "指定目标"}{" "}
              · {policyName(plan.player_policy)} · {visionName(plan)} ·{" "}
              {active
                ? active.player.name +
                  " · " +
                  active.player.archetype +
                  " · " +
                  duration(segmentTime(active)) +
                  " · " +
                  segmentSteps(active) +
                  " 步"
                : "AI 玩家有效报告 " + c.count + " / " + c.total}
            </small>
          </div>
        </div>
        <div
          className="reporttabs"
          role="group"
          aria-label="查看群体或个人报告"
        >
          <button aria-pressed={!active} onClick={() => pick()}>
            <Users />
            群体对比
          </button>
          {tasks.map((t) => (
            <button
              key={t.id}
              aria-pressed={active?.id === t.id}
              onClick={() => pick(t)}
            >
              <Avatar p={t.player} size={22} />
              {t.player.name}
            </button>
          ))}
        </div>
        <div className="report-meta">
          <small>
            {plan.build.name} · {plan.build.version} · {date(plan.created)} 创建
          </small>
          {plan.question ? (
            <ReportNote title="研究问题">{plan.question}</ReportNote>
          ) : (
            <small>自由观察</small>
          )}
          <div className="buttons">
            <button onClick={() => window.print()}>
              <Files />
              打印报告
            </button>
            <a href={"/v1/export/" + plan.id} download>
              <Download />
              导出报告
            </a>
            <a
              href={"/v1/reports/" + plan.id}
              download={"UnknownPlayer-" + plan.id + ".json"}
            >
              JSON
            </a>
          </div>
        </div>
      </section>
      {r && r.missing.length > 0 && (
        <aside className="notice warn">
          第 {r.missing.join("、")} 步证据不完整，关联结论已隐藏。
        </aside>
      )}
      {(!active || r) && (
        <ReportOverview
          key={active?.id || "group"}
          comparison={c}
          planId={plan.id}
          refresh={refresh}
          active={active}
          tasks={tasks}
          jump={jump}
        />
      )}
      {active && r && (
        <>
          <article className="card pad">
            <header>
              <h2>{active.player.name}的体验报告</h2>
              <button className="link" onClick={() => jump(active)}>
                <PlayCircle />
                查看回放
              </button>
            </header>
            <p>
              {active.player.archetype}　/　{active.finish}　/　{active.model}
            </p>
            {active.feedback_source && <h4>模型复盘</h4>}
            <p>{r.summary}</p>
            <h4>实际体验深度</h4>
            <p>
              {r.coverage}{" "}
              {plan.mode === "target" &&
                (active.feedback_source ? "· 模型对本段的判断 " : "· ") +
                  (r.goal_met ? "目标达成" : "目标尚未证实达成")}
            </p>
          </article>
          {active.feedback_source === "personal-feedback-v1" && (
            <FeedbackReview key={active.id} task={active} />
          )}
          <SegmentDetails task={active} jump={jump} />
          <article className="card pad">
            <h2>分项评价</h2>
            {r.scores.map((score) => (
              <button
                key={score.name}
                className="score"
                onClick={() => jump(active, score.event - 1)}
              >
                <b>{score.name}</b>
                <span className="meter">
                  <i style={{ width: score.score * 20 + "%" }} />
                </span>
                <strong>{score.score} / 5</strong>
                <p>{score.reason}</p>
                <span className="purple">#{score.event} ↗</span>
              </button>
            ))}
            <ReportNote title={"未评分的维度（" + r.unrated.length + "）"}>
              {r.unrated.join("、")}
              。缺乏有效证据、未覆盖或不适用，均不计零分。本试点无付费项。
            </ReportNote>
          </article>
          <article className="card pad">
            <h2>
              本段体验日记 <small>模拟自述 · 点击复核</small>
            </h2>
            {active.events.slice(active.prior_steps || 0).map((e) => (
              <button
                className="diary"
                key={e.id}
                onClick={() => jump(active, e.seq - 1)}
              >
                <b>
                  #{e.seq}　{e.emotion}
                </b>
                <span>
                  {e.diary}
                  <PlayerFeedback task={active} event={e} />
                  <small>
                    {evidenceText(r.evidence?.find((x) => x.event === e.seq))}
                  </small>
                </span>
                <ChevronRight />
              </button>
            ))}
          </article>
        </>
      )}
      {active && !r && (
        <Empty
          title={label(active)}
          desc={active.message || "体验完成后将生成个人报告。"}
          cta="查看进度"
          on={() => jump(active)}
        />
      )}
      {!active && (
        <>
          <article className="card pad">
            <header>
              <h2>
                样本覆盖　{c.count} / {c.total}
              </h2>
              <select
                style={{ width: 150 }}
                aria-label="对照排序"
                value={axis}
                onChange={(e) => sort(e.target.value)}
              >
                {["档案", "时长", "消费", "深度"].map((v) => (
                  <option value={v} key={v}>
                    按{v}对照
                  </option>
                ))}
              </select>
            </header>
            <p>
              同一版本 ·{" "}
              {plan.source
                ? "原档续玩"
                : plan.mode === "natural"
                  ? "自然游玩"
                  : "指定目标"}{" "}
              · 本段有退出意愿 {c.intentions} / {observed || "—"}。
              {c.count > observed &&
                "另有 " +
                  (c.count - observed) +
                  " 份报告没有本段回执，已排除。"}
              仅描述本次 AI 样本，不能外推至真实留存。
            </p>
            {isLimited(plan.vision_policy) && c.first_clicks && (
              <p>
                已完成报告按每人本段首次实际点击统计，清晰区内{" "}
                {c.first_clicks.inside} 人，区外 {c.first_clicks.outside}{" "}
                人，无点击 {c.first_clicks.none} 人。
                {!!c.first_clicks.unknown && (
                  <>另有 {c.first_clicks.unknown} 人位置未知。</>
                )}
                拦截和再看不算点击。
              </p>
            )}
            {ordered.map((t) => (
              <button className="personrow" key={t.id} onClick={() => pick(t)}>
                <Avatar p={t.player} />
                <div>
                  <b>{t.player.name}</b>
                  <small>{tag(t)}</small>
                </div>
                <p>
                  {t.report
                    ? t.finish +
                      " · " +
                      duration(segmentTime(t)) +
                      " · " +
                      segmentSteps(t) +
                      " 步"
                    : t.message || "未纳入有效分母"}
                </p>
                <Badge t={t} />
                <ChevronRight />
              </button>
            ))}
          </article>
          {c.repetitions.length > 0 && (
            <article className="card pad repeated">
              <header>
                <h2>
                  重复操作　{new Set(c.repetitions.map((x) => x.task)).size} /{" "}
                  {c.count} 名玩家
                </h2>
              </header>
              <p>
                连续 3 次及以上点击同一区域（横、纵坐标均相差不超过画面尺寸的
                3%）。这是行为线索，可能是正常操作，也可能是没有得到预期反馈。
              </p>
              {c.repetitions.map((x) => (
                <button
                  className="diary"
                  key={x.task + x.start}
                  onClick={() =>
                    jump(tasks.find((t) => t.id === x.task)!, x.start - 1)
                  }
                >
                  <PlayCircle />
                  <b>{x.player}</b>
                  <span>
                    第 {x.start}～{x.end} 步 · 连续 {x.end - x.start + 1} 次
                  </span>
                  <ChevronRight />
                </button>
              ))}
            </article>
          )}
          <article className="card pad">
            <header>
              <h2>维度对比</h2>
              <select
                style={{ width: 150 }}
                aria-label="评价维度"
                value={filter}
                onChange={(e) => by(e.target.value)}
              >
                <option value="">全部有效维度</option>
                {c.scores.map((x) => (
                  <option key={x.name}>{x.name}</option>
                ))}
              </select>
            </header>
            <p>
              仅汇总有证据的评分，点选分值查看对应动作。缺失样本不计入均分。
            </p>
            {c.scores.map((x) => (
              <section
                key={x.name}
                className={
                  "groupScore" +
                  (filter && x.name !== filter ? " print-only" : "")
                }
              >
                <div>
                  <b>
                    {x.name}　{String(x.mean)} / 5
                  </b>
                  <small>
                    有效 {x.n}/{c.total}　缺失 {x.missing}
                  </small>
                </div>
                <div className="grow">
                  {x.entries.map((e) => (
                    <button
                      key={e.task}
                      title={e.reason}
                      onClick={() =>
                        jump(tasks.find((t) => t.id === e.task)!, e.event - 1)
                      }
                    >
                      <span>{e.player}</span>
                      <span className="meter">
                        <i style={{ width: e.score * 20 + "%" }} />
                      </span>
                      <b>{e.score}</b>
                      <ArrowUpRight />
                    </button>
                  ))}
                </div>
              </section>
            ))}
            {!c.scores.length && <p>等待可复核样本。</p>}
          </article>
        </>
      )}
    </>
  );
}
