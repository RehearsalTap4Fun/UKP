import { useEffect, useRef, useState } from "react";
import {
  ArrowUpRight,
  ChevronLeft,
  ChevronRight,
  Clock3,
  Expand,
  FileText,
  ImageOff,
  MousePointer2,
  Pause,
  Play,
  ScanEye,
  Sparkles,
  X,
} from "lucide-react";
import {
  Task,
  Patience,
  Plan,
  activity,
  label,
  time,
  duration,
  terminal,
  limitText,
  policyName,
  isLimited,
  visionName,
  stepProgress,
  timeProgress,
} from "./types";
import { Avatar, Badge, Controls } from "./common";
import { PlayerFeedback, MemoryNote, evidenceText } from "./evidence";

function patienceText(p: Patience) {
  const when = (leave: number | null) =>
    leave ? `第 ${leave} 步离开` : "未离开";
  return (
    `剩 ${p.left}/${p.max}，${when(p.leave)}。换成` +
    p.others.map((x) => x.name + when(x.leave)).join("，") +
    "。扣分规则是假设值，仅供比较。"
  );
}

function PatienceStep({ patience, seq }: { patience: Patience; seq: number }) {
  const step = patience.steps.find((x) => x.seq === seq);
  if (!step) return null;
  return (
    <>
      <br />
      <b>耐心</b>
      {`${step.left}/${patience.max}`}
      {step.changes.map(
        (c) => ` · ${c.reason} ${c.points > 0 ? "+" : ""}${c.points}`,
      )}
    </>
  );
}

export type SessionProps = {
  task: Task;
  place: string;
  tasks: Task[];
  plan: Plan;
  focus: number;
  select: (t: Task, index?: number) => void;
  review: (t: Task) => void;
  control: (t: Task, v: string) => void;
};
export function Session({
  task: t,
  place,
  tasks,
  plan,
  select,
  review,
  focus,
  control,
}: SessionProps) {
  const [idx, setIndex] = useState(focus);
  const [side, frame] = useState<"before" | "after" | "personal" | "regions">(
    "after",
  );
  const [extraIndex, pickExtra] = useState(0);
  const [expanded, full] = useState(false),
    [auto, play] = useState(false);
  const [tab, setTab] = useState(0);
  function choose(value: number) {
    if (tab === 3 && value !== 3) frame("after");
    setTab(value);
  }
  const [clock, tick] = useState(0);
  const [broken, fail] = useState("");
  const list = useRef<HTMLDivElement>(null);
  const events = t.events,
    count = events.length,
    pos = idx < 0 ? count - 1 : Math.min(idx, count - 1),
    event = events[pos];
  const extras = [
    ...(t.rejections ?? []),
    ...(t.unused_views ?? []).map((v) => ({
      ...v,
      kind: "unused",
      attempt: v.vision?.attempt,
      reason:
        "未形成有效回执。保留当次生成的个人视图，无法据此断言模型已收到。",
    })),
  ];
  const extra = tab === 3 ? extras[extraIndex] : undefined;
  const limited = isLimited(t.vision_policy);
  const record = extra ?? event;
  const vision = record?.vision;
  const personal = side === "personal" || side === "regions";
  const live =
    !extra && idx === -1 && t.state === "running" && t.phase === "play";
  const name =
    live && t.preview
      ? "live.png?at=" + clock
      : personal
        ? record?.view_status === "ready"
          ? vision?.file
          : null
        : extra
          ? vision?.before
          : event?.[side] || t.preview;
  const url = name ? "/v1/frames/" + t.id + "/" + name : "";
  const viewLabel =
    record?.view_status === "pending"
      ? "个人视图待补传"
      : record?.view_status === "disabled"
        ? "未启用有限视野"
        : "个人视图缺失";
  const jump = (to: number) => {
    play(false);
    setIndex(to);
    if (to === -1 || !personal) frame("after");
    if (extra) choose(0);
  };
  useEffect(() => {
    if (live) {
      const timer = setInterval(() => tick(Date.now()), 1700);
      return () => clearInterval(timer);
    }
  }, [live]);
  useEffect(() => {
    if (!auto) return;
    const timer = setInterval(() => {
      if (pos >= count - 1) play(false);
      else setIndex(pos + 1);
    }, 1800);
    return () => clearInterval(timer);
  }, [auto, pos, count]);
  useEffect(() => {
    const cancel = (e: KeyboardEvent) => {
      if (e.key === "Escape") full(false);
    };
    window.addEventListener("keydown", cancel);
    return () => window.removeEventListener("keydown", cancel);
  }, []);
  useEffect(() => {
    if (tab === 0 && list.current) {
      const row = list.current.children[pos] as HTMLElement;
      if (row)
        list.current.scrollTop =
          row.offsetTop - list.current.clientHeight / 2 + row.offsetHeight / 2;
    }
  }, [tab, pos]);
  const togglePlay = () => {
    if (extra) choose(0);
    if (auto) {
      play(false);
      return;
    }
    if (pos >= count - 1) setIndex(0);
    play(true);
    if (!personal) frame("after");
  };
  const p = t.player;
  const { running, queued } = activity(tasks);
  return (
    <>
      <div className="session-bar card">
        <div className="session-name">
          <span className="purpleTile">
            <ScanEye />
          </span>
          <div>
            <h3>{plan.title}</h3>
            <small className="session-meta">
              <span>{plan.mode === "natural" ? "自然游玩" : "指定目标"}</span>
              <span>{plan.depth}</span>
              <span>{plan.players.length} 名玩家</span>
              <span>{visionName(t)}</span>
              {running + queued > 0 && (
                <span>
                  {running} 人运行 · {queued} 人排队
                </span>
              )}
            </small>
          </div>
        </div>
        <div className="buttons">
          <Controls t={t} control={control} />
          <button className="outline" onClick={() => review(t)}>
            <FileText />
            查看报告
            <ArrowUpRight size={14} />
          </button>
        </div>
      </div>
      <div className="viewer">
        <section className={"stage" + (expanded ? " expanded" : "")}>
          <div className="stagehead">
            <span className={"chip " + (live ? "active" : "")}>
              <i />
              {live
                ? "实时画面"
                : extra
                  ? extra.kind === "unused"
                    ? "未结算视图"
                    : "拦截回放"
                  : "体验回放"}
            </span>
            <small>
              {t.build.width} × {t.build.height}
            </small>
            <button
              title={expanded ? "缩小" : "放大画面"}
              onClick={() => full(!expanded)}
            >
              {expanded ? <X /> : <Expand />}
            </button>
          </div>
          <div className="screen">
            {url && broken !== url ? (
              <div
                className="shot"
                style={{ aspectRatio: t.build.width + "/" + t.build.height }}
              >
                <img
                  src={url}
                  alt={
                    p.name +
                    (personal && !live ? "的个人视图" : "的脱敏游戏画面")
                  }
                  onError={() => fail(url)}
                />
                {!live && side === "regions" && vision && (
                  <svg
                    className="gaze-overlay"
                    viewBox={`0 0 ${vision.size[0]} ${vision.size[1]}`}
                    aria-label="本次清晰区边界"
                  >
                    {vision.regions.map(([cx, cy, rx, ry], i) => (
                      <ellipse
                        key={i}
                        cx={cx}
                        cy={cy}
                        rx={rx}
                        ry={ry}
                        vectorEffect="non-scaling-stroke"
                      />
                    ))}
                  </svg>
                )}
                {!live &&
                  !extra &&
                  !personal &&
                  event &&
                  ["click", "nickname", "drag"].includes(event.kind) && (
                    <span
                      title="动作落点"
                      style={{
                        top: event.y * 100 + "%",
                        left: event.x * 100 + "%",
                      }}
                      className="touch"
                    />
                  )}
              </div>
            ) : (
              <div className="noframe">
                <ImageOff />
                <p>
                  {personal && !live
                    ? viewLabel
                    : extra
                      ? "该次尝试未保留画面"
                      : broken && url
                        ? "关键帧未保存或已过期"
                        : t.message || "等待执行端采集第一帧"}
                </p>
              </div>
            )}
          </div>
          <div className="playbar">
            <div className="seek">
              <button
                disabled={!count}
                onClick={togglePlay}
                title={auto ? "暂停回放" : "播放回放"}
              >
                {auto ? (
                  <Pause fill="currentColor" />
                ) : (
                  <Play fill="currentColor" />
                )}
              </button>
              <button
                title="上一步"
                disabled={pos <= 0}
                onClick={() => jump(pos - 1)}
              >
                <ChevronLeft />
              </button>
              <input
                type="range"
                aria-label="回放步骤"
                min={0}
                max={Math.max(1, count - 1)}
                disabled={count < 2}
                value={Math.max(0, pos)}
                onChange={(e) => jump(+e.target.value)}
              />
              <button
                disabled={pos >= count - 1}
                onClick={() => jump(pos + 1)}
                title="下一步"
              >
                <ChevronRight />
              </button>
              <span>
                {pos + 1} / {count}
              </span>
            </div>
            <div className="stamp">
              <span>
                {extra
                  ? extra.kind === "unused"
                    ? "无有效回执"
                    : "第 " + extra.decision + " 次决策 · 未发送"
                  : live && t.observed
                    ? time(t.observed)
                    : event
                      ? time(event.time)
                      : "等待采集"}
                {event && !live && !extra ? " · 第 " + event.seq + " 步" : ""}
              </span>
              <div>
                {(event || extra) &&
                  (["before", "after", "personal", "regions"] as const).map(
                    (s, i) =>
                      (i >= 2 && !limited) ||
                      (extra && (s === "after" || !vision)) ? null : (
                        <button
                          key={s}
                          className={s === side && !live ? "on" : ""}
                          aria-pressed={s === side && !live}
                          onClick={() => {
                            setIndex(pos);
                            frame(s);
                            play(false);
                          }}
                        >
                          {["操作前", "操作后", "玩家视图", "清晰范围"][i]}
                        </button>
                      ),
                  )}
                {t.state === "running" && (
                  <button className={live ? "on" : ""} onClick={() => jump(-1)}>
                    实时
                  </button>
                )}
              </div>
            </div>
          </div>
        </section>
        <section className="journal card">
          <div className="taskstrip">
            {tasks.map((x) => (
              <button
                key={x.id}
                title={
                  x.player.name + " · " + label(x) + " · " + stepProgress(x)
                }
                aria-pressed={t.id === x.id}
                className={t.id === x.id ? "on" : ""}
                onClick={() => select(x)}
              >
                <Avatar p={x.player} size={28} />
                {x.player.name}
                <i className={"dot " + x.state} />
              </button>
            ))}
          </div>
          <div className="playerhead">
            <Avatar p={p} size={45} />
            <div className="grow">
              <h3>
                {p.name} <small>{p.archetype}</small>
              </h3>
              <small>{p.experience}</small>
            </div>
            <Badge t={t} />
          </div>
          <div className="mini">
            <span>
              <Clock3 />
              {timeProgress(t)}
            </span>
            <span>
              <MousePointer2 />
              {stepProgress(t)}
              {t.prior_steps
                ? " · 新增 " + (count - t.prior_steps) + " 步"
                : ""}
            </span>
            <span>
              <Sparkles />
              {event?.emotion || "待体验"}
            </span>
          </div>
          {!terminal(t) && t.message && (
            <div className={"notice " + (t.state !== "running" ? "warn" : "")}>
              {t.message}
              {t.cause === "quota" && t.next
                ? " · " + time(t.next) + " 复查"
                : ""}
            </div>
          )}
          <div className="tabs">
            <button className={tab === 0 ? "on" : ""} onClick={() => choose(0)}>
              行动记录 <em>{count}</em>
            </button>
            <button className={tab === 1 ? "on" : ""} onClick={() => choose(1)}>
              玩家记忆
            </button>
            {!!extras.length && (
              <button
                className={tab === 3 ? "on" : ""}
                onClick={() => {
                  choose(3);
                  play(false);
                  pickExtra(0);
                  frame(limited ? "personal" : "before");
                }}
              >
                {t.unused_views?.length ? "其他尝试" : "拦截记录"}{" "}
                <em>{extras.length}</em>
              </button>
            )}
            <button className={tab === 2 ? "on" : ""} onClick={() => choose(2)}>
              任务信息
            </button>
          </div>
          <div className="timeline" ref={list}>
            {tab === 0 &&
              events.map((e, i) => (
                <button
                  className={"step " + (pos === i ? "current" : "")}
                  key={e.id}
                  onClick={() => jump(i)}
                >
                  <span className="stepnum">
                    {String(e.seq).padStart(2, "0")}
                  </span>
                  <div className="grow">
                    <div className="split">
                      <b>{e.label}</b>
                      <small>{duration(e.elapsed)}</small>
                    </div>
                    <p>{e.reason}</p>
                    {e.kind === "look" && (
                      <small className="purple">
                        再看一眼 · {e.played?.toFixed(2)} 秒 · 无输入
                      </small>
                    )}
                    {e.outside_clear && (
                      <small className="purple">
                        落点未看清 · 已按原坐标点击
                      </small>
                    )}
                    {e.view_status === "pending" && (
                      <small>个人视图待补传</small>
                    )}
                    {e.view_status === "missing" && <small>个人视图缺失</small>}
                    {i === pos && (
                      <div className="explain">
                        <b>所见</b>
                        {e.observation}
                        <br />
                        <b>预期</b>
                        {e.expected}
                        <br />
                        <b>回读</b>
                        {e.changed
                          ? "画面有变化，结果请看前后帧"
                          : "未见明显画面变化"}
                        {e.issue !== "无" && " · " + e.issue}
                        {e.forced_continue && (
                          <>
                            <br />
                            <b>按约束继续</b>
                            {e.requested_kind === "abandon"
                              ? "原意弃游"
                              : e.requested_kind === "complete"
                                ? "原意完成"
                                : "原意停止"}
                            ，改为等待
                          </>
                        )}
                        <PlayerFeedback task={t} event={e} />
                        {e.recalled && e.recalled.length > 0 && (
                          <small>
                            本次可见记忆　
                            {e.recalled.map((seq) => "#" + seq).join("、")}
                          </small>
                        )}
                        {e.memory_used && (
                          <small>沿用记忆 #{e.memory_used}</small>
                        )}
                        <small>
                          {evidenceText(
                            t.report?.evidence?.find(
                              (row) => row.event === e.seq,
                            ),
                          )}
                        </small>
                        <PatienceStep patience={t.patience} seq={e.seq} />
                      </div>
                    )}
                  </div>
                </button>
              ))}
            {tab === 1 &&
              events.map((e, i) => (
                <button
                  className="step"
                  key={e.id}
                  onClick={() => {
                    jump(i);
                    choose(0);
                  }}
                >
                  <span className="stepnum">{e.seq}</span>
                  <div>
                    <b>{e.emotion}</b>
                    <p>{e.diary}</p>
                    <MemoryNote event={e} task={t} />
                  </div>
                </button>
              ))}
            {tab === 3 &&
              extras.map((r, i) => (
                <button
                  className={"step " + (i === extraIndex ? "current" : "")}
                  key={r.vision?.file ?? r.decision}
                  onClick={() => {
                    pickExtra(i);
                    frame(limited ? "personal" : "before");
                    play(false);
                  }}
                >
                  <span className="stepnum">{r.decision ?? "—"}</span>
                  <div className="grow">
                    <b>
                      {r.kind === "unused"
                        ? "未结算视图"
                        : ((
                            {
                              click: "点按",
                              drag: "拖拽",
                              nickname: "昵称输入",
                              look: "再看",
                              scroll: "滚动",
                            } as Record<string, string>
                          )[r.kind] ?? "操作") + " · 未发送"}
                    </b>
                    <p>{r.reason}</p>
                    <small>
                      {r.decision && <>第 {r.decision} 次决策 · </>}执行尝试{" "}
                      {r.attempt} · 不计入实际输入
                    </small>
                  </div>
                </button>
              ))}
            {tab < 2 && !count && (
              <div className="muted pad">
                暂无记录。启动体验后，会在这里显示操作与游戏反馈。
              </div>
            )}
            {tab === 2 && (
              <dl>
                {Object.entries({
                  游戏版本: t.build.name + " / " + t.build.version,
                  玩家策略: policyName(t.player_policy),
                  视觉感知: visionName(t),
                  决策记录: `${t.segment?.decisions ?? count} 次决策 · ${t.segment?.looks ?? 0} 次再看 · ${t.segment?.skipped_count ?? 0} 次拦截`,
                  研究问题: plan.question || "自由观察",
                  玩家可见目标: plan.mode === "target" ? plan.goal : "自然探索",
                  运行上限: limitText(t.minutes, t.max_steps),
                  开局方式: t.prior_steps
                    ? "原档续玩 · 已继承 " +
                      t.prior_steps +
                      " 步和 " +
                      duration(t.prior_seconds || 0)
                    : "全新存档",
                  游玩动机: p.motivation,
                  模型: t.model,
                  执行设备: place,
                  "任务 ID": t.id,
                  结束原因: t.finish || t.message || "—",
                  本段首次退出意愿: t.segment?.first_intent
                    ? "第 " + t.segment.first_intent + " 步"
                    : "未记录",
                  历史首次退出意愿: t.first_intent
                    ? "第 " + t.first_intent + " 步"
                    : "未记录",
                  耐心推算: patienceText(t.patience),
                  实际运行: duration(t.wall ?? t.seconds) + "，含模型思考",
                }).map(([k, v]) => (
                  <div key={k}>
                    <dt>{k}</dt>
                    <dd>{v}</dd>
                  </div>
                ))}
              </dl>
            )}
          </div>
        </section>
      </div>
      {t.report && (
        <div className="card insight">
          <header>
            <span>
              <Sparkles />
              分析师摘要
            </span>
            <button className="link" onClick={() => review(t)}>
              查看完整报告 <ArrowUpRight />
            </button>
          </header>
          <p>{t.report.summary}</p>
        </div>
      )}
    </>
  );
}
