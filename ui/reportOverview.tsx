import { useId, useState } from "react";
import {
  ChevronDown,
  Focus,
  Layers,
  LoaderCircle,
  NotebookText,
  PlayCircle,
  Star,
  Zap,
} from "lucide-react";
import { Avatar } from "./common";
import { api, Compare, Finding, Report, Task } from "./types";
import { PlayerFeedback, evidenceText } from "./evidence";

const categories = ["全部", "需关注", "优化点", "亮点"] as const;
type Category = (typeof categories)[number];
type TopicCategory = Exclude<Category, "全部">;
const levels: Record<string, { category: TopicCategory; rank: number }> = {
  阻断: { category: "需关注", rank: 0 },
  明显摩擦: { category: "需关注", rank: 1 },
  轻微不便: { category: "优化点", rank: 2 },
  正向反馈: { category: "亮点", rank: 3 },
};
type Evidence = { finding: Finding; task: Task };
type Topic = {
  key: string;
  title: string;
  category: TopicCategory;
  rank: number;
  lead: Finding;
  people: Map<string, Task>;
  records: Evidence[];
};
type Jump = (t: Task, i?: number) => void;

// Both inputs have already been checked against the original event frames.
function groupFindings(comparison: Compare, tasks: Task[], active?: Task) {
  const groups = new Map<string, Topic>();
  function add(
    finding: Finding,
    task: Task,
    group?: { key: string; title: string },
  ) {
    const { category, rank } = levels[finding.severity] ?? levels["明显摩擦"];
    const title = group?.title || finding.title.trim();
    const key = group?.key ?? category + "/" + title;
    let topic = groups.get(key);
    if (!topic) {
      topic = {
        key,
        title,
        category,
        rank,
        lead: finding,
        people: new Map(),
        records: [],
      };
      groups.set(key, topic);
    }
    if (rank < topic.rank) {
      topic.category = category;
      topic.rank = rank;
      topic.lead = finding;
    }
    topic.people.set(task.player.id, task);
    topic.records.push({ finding, task });
  }
  if (active) {
    active.report?.findings.forEach((f) => add(f, active));
  } else {
    const byId = new Map(tasks.map((t) => [t.id, t]));
    const grouped = comparison.grouping?.state === "ready";
    const assignments = new Map<number, { key: string; title: string }>();
    comparison.grouping?.groups?.forEach(({ title, members }) => {
      const group = { key: "merged/" + members.join("-"), title };
      for (const index of members) assignments.set(index, group);
    });
    comparison.findings.forEach((f, index) => {
      const task = byId.get(f.task);
      if (!task) return;
      // Unassigned rows stay distinct, even if two unrelated titles match.
      const group = grouped
        ? (assignments.get(index) ?? { key: "single/" + index, title: f.title })
        : undefined;
      add(f, task, group);
    });
  }
  return [...groups.values()].sort(
    (a, b) => a.rank - b.rank || b.people.size - a.people.size,
  );
}

function firstSentence(text: string) {
  return text.trim().split(/(?<=[。！？])/u, 1)[0];
}

function summarize(topics: Topic[], count: number, report?: Report | null) {
  const first = topics[0];
  if (report) {
    return {
      headline: first?.title || "个人体验摘要",
      overview: firstSentence(first?.lead.evidence || report.summary),
    };
  }
  if (!count) {
    return {
      headline: "等待首份有效报告",
      overview: "玩家完成体验并生成报告后，这里会自动汇总结果。",
    };
  }
  if (!first) {
    return {
      headline: "暂无可核实的发现",
      overview: "现有记录不足以归纳具体问题或亮点，可在下方核对样本与评分。",
    };
  }

  const primary = topics.filter((t) => t.category === first.category);
  const affected = new Set(primary.flatMap((t) => [...t.people.keys()])).size;
  const labels = {
    需关注: "项问题需关注",
    优化点: "项可优化",
    亮点: "项体验亮点",
  };
  const headline = `${primary.length} ${labels[first.category]}，涉及 ${affected} / ${count} 名玩家`;
  const examples = primary.slice(0, 2).map((t) => {
    const source =
      t.people.size === 1
        ? t.records[0].task.player.name
        : t.people.size + " 人";
    return "「" + t.title + "」（" + source + "）";
  });
  const focus = first.category === "亮点" ? "值得保留的是" : "优先关注";
  return { headline, overview: focus + examples.join("和") + "。" };
}

function Conclusion({
  topics,
  comparison,
  active,
}: {
  topics: Topic[];
  comparison: Compare;
  active?: Task;
}) {
  const report = active?.report;
  const first = topics[0];
  const highlight = topics.find((t) => t.category === "亮点");
  const positiveOnly = first?.category === "亮点";
  const count = comparison.count;
  const { headline, overview } = summarize(topics, count, report);
  const scores = report ? report.scores : comparison.scores;
  const preferred = ["新手体验", "策略深度", "成长体验"];
  const names = [...new Set([...preferred, ...scores.map((s) => s.name)])];
  const shown = names
    .flatMap((n) => scores.filter((s) => s.name === n))
    .slice(0, 3);
  return (
    <article className="card conclusion">
      <div className="grow">
        <div className="conclusion-label">
          <Focus />
          {report ? "个人结论" : "全局结论"}
        </div>
        <h2>{headline}</h2>
        <p>{overview}</p>
        {first?.lead.suggestion && (
          <div className="takeaway">
            <b>
              <Zap />
              {positiveOnly ? "保留建议" : "优先建议"}
            </b>
            <span>{firstSentence(first.lead.suggestion)}</span>
          </div>
        )}
        {!positiveOnly && highlight && (
          <div className="takeaway positive">
            <b>
              <Star />
              体验亮点
            </b>
            <span>
              {highlight.title}
              {!report && "（" + highlight.people.size + " 人）"}
            </span>
          </div>
        )}
      </div>
      {shown.length > 0 && (
        <div className="brief-scores">
          <div className="split">
            <b>{report ? "个人评分" : "分项平均分"}</b>
            <small>满分 5 分</small>
          </div>
          {shown.map((s) => {
            const value = "mean" in s ? s.mean : s.score;
            return (
              <div key={s.name} className="brief-score">
                <span>
                  {s.name}
                  {"n" in s && s.n < count && <small>{s.n} 人评分</small>}
                </span>
                <span className="meter">
                  <i style={{ width: value * 20 + "%" }} />
                </span>
                <b>{Number.isInteger(value) ? value.toFixed(1) : value}</b>
              </div>
            );
          })}
        </div>
      )}
    </article>
  );
}

function RecordDetail({
  record,
  jump,
  showTitle,
}: {
  record: Evidence;
  jump: Jump;
  showTitle: boolean;
}) {
  const { finding: f, task } = record;
  const e = task.events[f.event - 1];
  return (
    <section className="finding-record">
      <div className="finding-event">
        <header>
          <b>
            <NotebookText />
            {task.player.name} · 第 {f.event} 步 · {e?.label}
          </b>
          <small>
            {f.severity}
            {e?.emotion && " · " + e.emotion}
          </small>
          <button className="link" onClick={() => jump(task, f.event - 1)}>
            <PlayCircle />
            回放第 {f.event} 步
          </button>
        </header>
        {showTitle && <h4>{f.title}</h4>}
        {e?.diary && <p>“{e.diary}”</p>}
        {e && <PlayerFeedback task={task} event={e} />}
        <small>
          {evidenceText(
            task.report?.evidence?.find((row) => row.event === f.event),
          )}
        </small>
      </div>
      <dl>
        {Object.entries({
          观察证据: f.evidence,
          可能原因: f.inference,
          其他解释: f.alternative,
          影响人群: f.impact,
          改进建议: f.suggestion,
          复测方法: f.retest,
        }).map(([label, value]) => (
          <div
            key={label}
            className={label === "改进建议" ? "record-advice" : undefined}
          >
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function FindingRow({
  topic,
  personal,
  filtered,
  jump,
}: {
  topic: Topic;
  personal: boolean;
  filtered: boolean;
  jump: Jump;
}) {
  const [open, toggle] = useState(false);
  const id = useId();
  const people = [...topic.people.values()];
  const steps = [
    ...new Set(topic.records.map((rec) => rec.finding.event)),
  ].sort((a, b) => a - b);
  return (
    <article className={"finding" + (filtered ? " print-only" : "")}>
      <button
        className="finding-grid finding-trigger"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => toggle(!open)}
      >
        <span className="finding-severity" data-level={topic.lead.severity}>
          {topic.lead.severity}
        </span>
        <b>{topic.title}</b>
        <span className="finding-tip">
          {firstSentence(topic.lead.suggestion) || "暂无建议"}
        </span>
        {personal ? (
          <span className="finding-people">第 {steps.join("、")} 步</span>
        ) : (
          <span
            className="finding-people"
            title={people.map((t) => t.player.name).join("、")}
          >
            {people.slice(0, 3).map((t) => (
              <Avatar p={t.player} key={t.player.id} size={22} />
            ))}
            {people.length === 1 && <span>{people[0].player.name}</span>}
            <small>{people.length} 人</small>
          </span>
        )}
        <ChevronDown />
      </button>
      <div id={id} className={open ? "" : "print-only"}>
        {topic.records.map((record, i) => (
          <RecordDetail
            key={record.task.id + "/" + i}
            record={record}
            showTitle={!personal && topic.records.length > 1}
            jump={jump}
          />
        ))}
      </div>
    </article>
  );
}

function GroupingStatus({
  comparison,
  planId,
  refresh,
  total,
}: {
  comparison: Compare;
  planId: string;
  refresh: () => Promise<void>;
  total: number;
}) {
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const info = comparison.grouping;
  if (
    comparison.total < 2 ||
    info?.state === "skipped" ||
    info?.state === "waiting"
  )
    return null;
  if (!info) return <small>工作台空闲后重启，即可使用同类问题归纳。</small>;
  if (info.state === "pending") return <small>所有玩家结束后自动归纳</small>;
  if (info.state === "ready")
    return (
      <span className="grouping-ready" role="status">
        <Layers /> {comparison.findings.length} 条发现已归纳为 {total} 项
      </span>
    );
  if (submitting || info.state === "running")
    return (
      <span className="grouping-ready" role="status">
        <LoaderCircle className="spin" />
        正在归纳同类问题…
      </span>
    );
  async function submit() {
    setSubmitting(true);
    setError("");
    try {
      await api("reports/" + planId + "/group", {});
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  }
  return (
    <div className="grouping-action">
      <small role="status">
        {error || info.message || "仅使用已核实的发现文本，调用一次 Codex"}
      </small>
      <button className="outline" onClick={submit}>
        <Layers />
        {info.state === "failed" ? "重试归纳" : "归纳同类问题"}
      </button>
    </div>
  );
}

export function ReportOverview({
  comparison,
  planId,
  refresh,
  tasks,
  active,
  jump,
}: {
  comparison: Compare;
  planId: string;
  refresh: () => Promise<void>;
  tasks: Task[];
  active?: Task;
  jump: Jump;
}) {
  const [filter, choose] = useState<Category>("全部");
  const topics = groupFindings(comparison, tasks, active);
  const count = (cat: Category) =>
    cat === "全部"
      ? topics.length
      : topics.filter((t) => t.category === cat).length;
  return (
    <>
      <Conclusion topics={topics} comparison={comparison} active={active} />
      <section className="card findings" aria-label="体验发现与建议">
        <div className="finding-tools">
          <div role="group" aria-label="按发现分类筛选">
            {categories.map((cat) => (
              <button
                key={cat}
                aria-pressed={filter === cat}
                onClick={() => choose(cat)}
              >
                {cat}
                <span>{count(cat)}</span>
              </button>
            ))}
          </div>
          {active ? (
            <small>按严重度排序</small>
          ) : (
            <GroupingStatus
              comparison={comparison}
              planId={planId}
              refresh={refresh}
              total={topics.length}
            />
          )}
        </div>
        <div className="finding-grid finding-columns">
          <span>程度</span>
          <span>体验发现</span>
          <span>改进建议</span>
          <span>{active ? "操作步骤" : "涉及玩家"}</span>
        </div>
        {topics.map((topic) => (
          <FindingRow
            key={topic.key}
            topic={topic}
            personal={!!active}
            filtered={filter !== "全部" && filter !== topic.category}
            jump={jump}
          />
        ))}
        {!count(filter) && (
          <p
            className={"finding-empty" + (topics.length ? " screen-only" : "")}
            role="status"
          >
            {!topics.length
              ? "暂无可核实的发现。"
              : "暂无「" + filter + "」记录。"}
          </p>
        )}
      </section>
    </>
  );
}
