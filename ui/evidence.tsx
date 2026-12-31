import {
  Task,
  EventRow,
  EvidenceRow,
  duration,
  policyName,
  visionName,
} from "./types";

const resultNames = { met: "符合预期", unmet: "预期落空", unknown: "结果不明" };
const progressNames = {
  closer: "更接近目标",
  setback: "倒退",
  same: "无进展",
  unknown: "进展不明",
};
const memoryNames = {
  hypothesis: "猜测",
  supported: "得到支持",
  questioned: "受到质疑",
  goal: "未完目标",
};
const intent = (seq?: number | null) => (seq ? "第 " + seq + " 步" : "未记录");
const cost = (ms?: number | null) =>
  ms == null ? "未记录" : (ms / 1000).toFixed(2) + " 秒";
const coordinate = ({ x, y }: { x: number; y: number }) =>
  `（${(x * 100).toFixed(1)}%，${(y * 100).toFixed(1)}%）`;

export function evidenceText(row?: EvidenceRow) {
  if (!row) return "";
  if (row.review_status === "legacy") return "旧版未记录送审范围";
  if (row.review_status === "missing") return "文件或回执缺失";
  if (row.review_status === "paired") return "文字及前后帧已送审";
  if (row.review_status === "omitted") return "未送审";
  return (
    "仅送审" +
    [
      row.text_sent && "文字",
      row.before_sent && "前帧",
      row.after_sent && "后帧",
    ]
      .filter(Boolean)
      .join("、")
  );
}

export function PlayerFeedback({
  task,
  event,
}: {
  task: Task;
  event: EventRow;
}) {
  if (
    !event.assessment ||
    event.assessment === "legacy" ||
    event.assessment === "not_applicable"
  )
    return null;
  const next =
    task.vision_policy === "limited-v1"
      ? task.events.find((row) => row.feedback?.event_id === event.id)
      : task.events[event.seq];
  const fb = next?.feedback;
  if (
    event.assessment !== "assessed" ||
    !next ||
    !fb ||
    fb.event_id !== event.id
  ) {
    return (
      <span className="feedback-note">
        {event.assessment === "unassessed_terminal"
          ? "终局未评估 · 没有下一步自述"
          : event.assessment === "pending"
            ? "等待下一步观察"
            : "观察不连续，无法归因"}
      </span>
    );
  }
  return (
    <span className="feedback-note">
      <b>本人判断 · #{next.seq}</b>
      {resultNames[fb.result]} · {progressNames[fb.progress]}
      {fb.evidence && (
        <>
          <br />
          {fb.evidence}
        </>
      )}
      <br />
      判断时　{next.label} · {next.emotion}
    </span>
  );
}

export function MemoryNote({ event, task }: { event: EventRow; task: Task }) {
  const changedBy = task.events.find((e) => e.memory_revises === event.seq);
  return (
    <>
      {event.memory_used && <small>沿用记忆 #{event.memory_used}</small>}
      {event.memory && (
        <p className="purple">
          {event.memory_status ? memoryNames[event.memory_status] : "记住了"}
          {event.memory_revises && " · 修订 #" + event.memory_revises}
          {event.memory_version &&
            event.memory_version > 1 &&
            " · 第 " + event.memory_version + " 版"}
          {changedBy && " · 后由 #" + changedBy.seq + " 修订"}
          <br />
          {event.memory}
        </p>
      )}
    </>
  );
}

export function SegmentDetails({
  task,
  jump,
}: {
  task: Task;
  jump: (t: Task, index: number) => void;
}) {
  const stats = task.segment;
  if (!stats) return null;
  const ms = stats.timing_ms;
  const rows = task.report?.evidence || [];
  const pairs = task.report?.reviewed || [];
  const legacy = rows.some((r) => r.review_status === "legacy");
  const feedback = task.events
    .slice(task.prior_steps || 0)
    .flatMap((e) => (e.feedback ? [e.feedback] : []));
  const opportunities =
    stats.feedback?.opportunities ?? Math.max(stats.steps - 1, 0);
  const assessed = stats.feedback?.assessed ?? feedback.length;
  return (
    <article className="card pad segment-info">
      <header>
        <h2>本段记录与证据</h2>
        <small>
          {policyName(task.player_policy)} · {visionName(task)}
        </small>
      </header>
      <div className="segment-figures">
        <div>
          <small>本段决策</small>
          <b>
            {stats.decisions ?? stats.steps} 次 · 输入 {stats.inputs} 次
          </b>
        </div>
        <div>
          <small>本段用时</small>
          <b>{duration(stats.seconds)}</b>
        </div>
        <div>
          <small>首次退出意愿</small>
          <b>{intent(stats.first_intent)}</b>
        </div>
        <div>
          <small>按约束继续</small>
          <b>{stats.forced} 次</b>
        </div>
      </div>
      {task.vision_policy === "limited-v1" && (
        <p>
          再看 {stats.looks ?? 0} 次 · 拦截 {stats.skipped_count} 次 ·
          {stats.first_click
            ? ` 首次点击 #${stats.first_click.seq}（${stats.first_click.outside_clear ? "落点未看清" : "清晰区内"}）`
            : " 无实际点击"}
          。清晰范围只表示可见机会，无法证明实际阅读。
          {stats.first_intent_point && (
            <>
              <br />
              首次点按意图{coordinate(stats.first_intent_point)} · 实际落点
              {stats.first_click ? coordinate(stats.first_click) : "无"}
              ，从左上角起算。
            </>
          )}
        </p>
      )}
      {task.prior_steps ? (
        <p>
          原档续玩 · 继承 {task.prior_steps} 步，间隔 {cost(stats.interval_ms)}
          。累计 {task.events.length} 步 · {duration(task.seconds)}
          ，历史首次退出意愿 {intent(task.first_intent)}。
        </p>
      ) : null}
      {task.player_policy === "feedback-v1" && (
        <p>
          本人反馈 {assessed}/{opportunities}{" "}
          {task.vision_policy === "limited-v1" ? "次可核对输入" : "个相邻步骤"}{" "}
          ·{" "}
          {Object.entries(resultNames)
            .map(
              ([key, label]) =>
                label + " " + feedback.filter((f) => f.result === key).length,
            )
            .join(" · ")}
          。
          {opportunities > assessed &&
            "有 " + (opportunities - assessed) + " 处观察不连续，无法归因。"}
          {stats.steps > 0 && "末步无后续自述。"}
        </p>
      )}
      {legacy ? (
        <p>旧版未记录送审范围，图文覆盖未知。</p>
      ) : (
        <>
          <div className="review-links">
            <b>
              成对送审 {pairs.length}/{stats.steps} 步
            </b>
            {pairs.map((i) => (
              <button key={i} onClick={() => jump(task, i - 1)}>
                #{i} ↗
              </button>
            ))}
          </div>
          <small>
            成对送审包含文字和操作前后帧。点击编号查看回放，图文含义仍需核对。
          </small>
        </>
      )}
      <details>
        <summary>运行计时与未执行操作</summary>
        <p>
          取帧 {cost(ms.capture)} · 模型耗时 {cost(ms.inference)} · 输入检查{" "}
          {cost(ms.preflight)} · 执行 {cost(ms.execution)}（含等待{" "}
          {cost(ms.settle)}） · 回读 {cost(ms.readback)}
        </p>
        <p>
          决策拦截 {stats.skipped_count} 次（{cost(stats.skipped_ms)}） ·
          超时截断 {cost(stats.cutoff_ms)} · 过期丢弃 {stats.stale_count} 次（
          {cost(stats.stale_ms)}，未计入预算）。模拟反应时间未校准。
        </p>
      </details>
    </article>
  );
}
