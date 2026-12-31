import { useEffect, useState } from "react";
import { ArrowUpRight, ChevronDown } from "lucide-react";
import { api, Task } from "./types";

const statuses = { new: "新出现", existing: "原本就有", unknown: "无法核对" };
const reactions = {
  changed: "落点附近有变化",
  unchanged: "未见局部变化",
  unknown: "无法核对",
};
const goals = { unknown: "未确认", met: "达成", unmet: "未达成" };
const causes = { unknown: "未确认", yes: "是", no: "否" };
const judgments = { met: "符合预期", unmet: "预期落空", unknown: "结果不明" };

type Check = {
  event: number;
  observed: number;
  status: keyof typeof statuses;
  reaction: keyof typeof reactions;
  achievement: keyof typeof goals;
  causation: keyof typeof causes;
  delayed: boolean;
  point?: [number, number];
  reason?: string;
  review_id?: string;
};

function ReviewRow({
  task,
  row,
  path,
}: {
  task: Task;
  row: Check;
  path: string;
}) {
  const [expanded, expand] = useState(false);
  const [saved, setSaved] = useState(row);
  const [goal, setGoal] = useState(row.achievement);
  const [cause, setCause] = useState(row.causation);
  const [busy, setBusy] = useState(false);
  const [message, tell] = useState("");
  const input = task.events[row.event - 1];
  const seen = task.events[row.observed - 1];
  const fb = seen?.feedback;
  if (!input || !fb || fb.event_id !== input.id) return null;
  const images = [
    ["操作前", input.before],
    ["操作后", input.after],
    ["本人判断时", seen.before],
  ];
  const dirty = saved.achievement !== goal || saved.causation !== cause;
  async function save() {
    setBusy(true);
    try {
      const updated = await api<Check>(path, {
        event: row.event,
        review_id: row.review_id,
        achievement: goal,
        causation: cause,
      });
      setSaved(updated);
      tell("已保存");
    } catch (e) {
      tell(e instanceof Error ? e.message : "保存失败，请重新载入报告");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="review-row">
      <div className="review-heading">
        <b>
          #{input.seq}　{input.label}
        </b>
        <span className={"review-status " + row.status}>
          {statuses[row.status]}
          {row.delayed ? " · 延迟出现" : ""}
        </span>
        <button
          className="link screen-only"
          aria-expanded={expanded}
          onClick={() => expand(!expanded)}
        >
          {expanded ? "收起画面" : "核对画面"} <ChevronDown />
        </button>
      </div>
      <p>
        本人判断 · #{seen.seq}　{judgments[fb.result]}
        {fb.evidence && " · " + fb.evidence}
      </p>
      {row.reason && <small>{row.reason}</small>}
      <dl className="review-results">
        <div>
          <dt>界面反应</dt>
          <dd>{reactions[row.reaction]}</dd>
        </div>
        <div>
          <dt>达成预期</dt>
          <dd>{goals[saved.achievement]}</dd>
        </div>
        <div>
          <dt>由本次操作造成</dt>
          <dd>{causes[saved.causation]}</dd>
        </div>
      </dl>
      {expanded && (
        <div className="review-detail screen-only">
          <p>当时预期　{input.expected}</p>
          {row.point ? (
            <>
              <div className="review-images">
                {images.map(([title, name]) => {
                  const url =
                    "/v1/frames/" + task.id + "/" + encodeURIComponent(name);
                  return (
                    <a key={title} href={url} target="_blank" rel="noreferrer">
                      <span>
                        {title} <ArrowUpRight size={13} />
                      </span>
                      <div>
                        <img src={url} alt={title + "的完整脱敏画面"} />
                        <i
                          style={{
                            left: row.point![0] * 100 + "%",
                            top: row.point![1] * 100 + "%",
                          }}
                        />
                      </div>
                    </a>
                  );
                })}
              </div>
              <small>圆圈标出玩家所指的位置。点开图片可看全尺寸画面。</small>
            </>
          ) : (
            <small>缺少可对齐的依据。可从本段体验日记进入回放。</small>
          )}
          {row.review_id && (
            <>
              <p>
                {row.status === "existing"
                  ? "这条线索在操作前已经存在，不能据此确认成功或归因。"
                  : "核实物品、数量和来源后再标记。自动增长或弹窗关闭后露出的旧内容也可能显示为「新出现」。"}
              </p>
              <div className="review-controls">
                <label>
                  是否达成预期
                  <select
                    aria-label="是否达成预期"
                    value={goal}
                    disabled={busy}
                    onChange={(e) => {
                      setGoal(e.target.value as Check["achievement"]);
                      tell("");
                    }}
                  >
                    {Object.entries(goals).map(([key, label]) => (
                      <option
                        key={key}
                        value={key}
                        disabled={key === "met" && row.status !== "new"}
                      >
                        {label}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  是否由本次操作造成
                  <select
                    aria-label="是否由本次操作造成"
                    value={cause}
                    disabled={busy}
                    onChange={(e) => {
                      setCause(e.target.value as Check["causation"]);
                      tell("");
                    }}
                  >
                    {Object.entries(causes).map(([key, label]) => (
                      <option
                        key={key}
                        value={key}
                        disabled={key === "yes" && row.status !== "new"}
                      >
                        {label}
                      </option>
                    ))}
                  </select>
                </label>
                <button
                  className="primary"
                  disabled={busy || !dirty}
                  onClick={save}
                >
                  {busy ? "保存中…" : "保存核对"}
                </button>
                <small role="status">{message}</small>
              </div>
            </>
          )}
        </div>
      )}
    </section>
  );
}

export function FeedbackReview({ task }: { task: Task }) {
  const path = "reports/" + task.plan + "/feedback/" + task.id;
  const [rows, setRows] = useState<Check[]>();
  const [error, fail] = useState("");
  useEffect(() => {
    let active = true;
    api<Check[]>(path)
      .then((data) => {
        if (active) setRows(data);
      })
      .catch(() => {
        if (active) fail("核对记录暂时不可用，请重新载入报告。");
      });
    return () => {
      active = false;
    };
  }, [path]);
  if (rows?.length === 0) return null;
  return (
    <article className="card pad feedback-review">
      <h2>操作反馈核对</h2>
      <p>
        按玩家指出的位置比较完整脱敏画面。新出现只表示时间先后，预期与因果由研究者核实。标记只保存在报告中。
      </p>
      {error ? (
        <p className="danger">{error}</p>
      ) : !rows ? (
        <small>正在核对画面…</small>
      ) : (
        rows.map((row) => (
          <ReviewRow key={row.event} task={task} path={path} row={row} />
        ))
      )}
    </article>
  );
}
