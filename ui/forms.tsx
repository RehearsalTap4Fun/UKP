import { useState, FormEvent } from "react";
import { Check, LoaderCircle, Wand2, Play, ShieldCheck } from "lucide-react";
import {
  State,
  Project,
  Player,
  id,
  api,
  Plan,
  elsewhere,
  PlayerPolicy,
  VisionPolicy,
  duration,
  activity,
  isLimited,
} from "./types";
import { Dialog, Avatar } from "./common";
type Base = {
  close: () => void;
  save: (route: string, body: unknown) => Promise<void>;
};
function Footer({
  close,
  submit,
  disabled = false,
}: {
  close: () => void;
  submit: string;
  disabled?: boolean;
}) {
  return (
    <footer>
      <button type="button" className="outline" onClick={close}>
        取消
      </button>
      <button type="submit" className="primary" disabled={disabled}>
        {submit === "开始体验" ? <Play /> : <Check />}
        {submit}
      </button>
    </footer>
  );
}
type Limit = { unlimited: boolean; value: string };
function PlanLimit({
  name,
  limit,
  onChange,
}: {
  name: "minutes" | "steps";
  limit: Limit;
  onChange: (limit: Limit) => void;
}) {
  const time = name === "minutes";
  return (
    <div className="plan-limit">
      <div className="limit-heading">
        <label htmlFor={name}>
          {time ? "每人最长时间（分钟）" : "每人最多决策次数"}
        </label>
        <label className="safe">
          <input
            type="checkbox"
            aria-label={time ? "时间不限" : "决策次数不限"}
            checked={limit.unlimited}
            onChange={(e) =>
              onChange({ ...limit, unlimited: e.target.checked })
            }
          />
          不限
        </label>
      </div>
      <input
        id={name}
        name={name}
        type="number"
        min={1}
        max={time ? 240 : 500}
        required={!time && !limit.unlimited}
        disabled={limit.unlimited}
        placeholder={limit.unlimited ? "不限" : time ? "按玩家档案" : "1–500"}
        value={limit.unlimited ? "" : limit.value}
        onChange={(e) => onChange({ ...limit, value: e.target.value })}
      />
    </div>
  );
}

export function ParallelSettings({
  s,
  refresh,
}: {
  s: State;
  refresh: () => Promise<void>;
}) {
  const [draft, setDraft] = useState<number>();
  const [saving, setSaving] = useState(false);
  const [result, setResult] = useState("");
  const { running, queued } = activity(s.tasks);
  const current = s.max_parallel;
  const ceiling = s.parallel_ceiling;
  if (!current || !ceiling)
    return (
      <section className="card pad">
        <h2>{s.local === false ? "工作台所在电脑的" : "本机"}并行体验</h2>
        <p>当前后台仅支持串行体验。请在工作台空闲时双击 Start.cmd 升级。</p>
      </section>
    );
  async function saveLimit() {
    if (draft === undefined || saving) return;
    setSaving(true);
    setResult("");
    try {
      await api("settings", { max_parallel: draft });
      await refresh();
      setDraft(undefined);
      setResult("已保存");
    } catch (error) {
      setResult((error as Error).message);
    } finally {
      setSaving(false);
    }
  }
  return (
    <section className="card pad parallel-settings">
      <header>
        <h2>{s.local === false ? "工作台所在电脑的" : "本机"}并行体验</h2>
        <small>
          {running} 人运行 · {queued} 人排队
        </small>
      </header>
      <div className="row">
        <label htmlFor="max-parallel">最多同时运行的角色数</label>
        <select
          id="max-parallel"
          value={draft ?? current}
          disabled={saving}
          onChange={(e) => {
            setDraft(Number(e.target.value));
            setResult("");
          }}
        >
          {Array.from({ length: ceiling }, (_, i) => (
            <option key={i} value={i + 1}>
              {i + 1} 人{i === 4 ? "（默认）" : i === 0 ? "（串行）" : ""}
            </option>
          ))}
        </select>
        <button
          className="primary"
          disabled={saving || draft === undefined || draft === current}
          onClick={saveLimit}
        >
          {saving ? "保存中…" : "保存并发设置"}
        </button>
        <small role="status">{result}</small>
      </div>
      <small>
        所有项目和计划共用此上限。调高后自动补位。调低时保留正在运行的角色，人数低于新上限后再补位。
      </small>
      <small>
        每个角色独立运行浏览器，共用同一订阅。并行人数越多，通常占用的内存越多，额度消耗也越快。
      </small>
    </section>
  );
}

export function ProviderSettings({
  s,
  refresh,
}: {
  s: State;
  refresh: () => Promise<void>;
}) {
  const [saving, setSaving] = useState(false);
  const [result, setResult] = useState("");
  const [limit, setLimit] = useState<string>();
  const [capping, setCapping] = useState(false);
  if (!s.provider) return null;
  async function save(change: object) {
    setSaving(true);
    setResult("");
    try {
      await api("settings", change);
      await refresh();
      setLimit(undefined);
      setCapping(false);
      setResult("已保存");
    } catch (error) {
      setResult((error as Error).message);
    } finally {
      setSaving(false);
    }
  }
  const capped = capping || !!s.budget_usd;
  const shown = limit ?? String(s.budget_usd ?? 5);
  return (
    <section className="card pad parallel-settings">
      <header>
        <h2>{s.local === false ? "工作台所在电脑的" : "本机"}模型来源</h2>
        <small>
          {s.subscription} · {s.model}
        </small>
      </header>
      <div className="row">
        <label htmlFor="provider">扮演玩家和写报告的模型</label>
        <select
          id="provider"
          value={s.provider}
          disabled={saving}
          onChange={(e) => save({ provider: e.target.value })}
        >
          <option value="codex">Codex</option>
          <option value="claude">Claude</option>
        </select>
        <small role="status">{result}</small>
      </div>
      <small>
        游戏画面会发给所选的服务商。只影响之后发布的计划，已发布的任务沿用当时的模型。
      </small>
      {s.provider === "claude" && (
        <>
          <div className="row">
            <label htmlFor="budget-mode">花费控制</label>
            <select
              id="budget-mode"
              value={capped ? "capped" : "subscription"}
              disabled={saving}
              onChange={(e) => {
                if (e.target.value === "capped") setCapping(true);
                else if (s.budget_usd) save({ budget_usd: null });
                else {
                  setCapping(false);
                  setLimit(undefined);
                }
              }}
            >
              <option value="subscription">订阅模式（不限花费）</option>
              <option value="capped">设花费上限</option>
            </select>
          </div>
          {capped && (
            <div className="row">
              <label htmlFor="budget">上限（美元）</label>
              <input
                id="budget"
                type="number"
                min="0.1"
                max="1000"
                step="0.1"
                value={shown}
                disabled={saving}
                onChange={(e) => setLimit(e.target.value)}
              />
              <button
                className="primary"
                disabled={
                  saving ||
                  !(Number(shown) > 0) ||
                  (!capping && limit === undefined)
                }
                onClick={() => save({ budget_usd: Number(shown) })}
              >
                保存并重新计数
              </button>
            </div>
          )}
          <small>
            已用约 ${(s.spent_usd ?? 0).toFixed(2)}。金额由 Claude Code
            按接口价折算，不是账单。
            {capped
              ? "达到上限后任务暂停等待，多人并行时可能略微超出。"
              : "任务会一直用到订阅额度耗尽，再等额度恢复后继续。因上限暂停的任务也会自动继续。"}
          </small>
        </>
      )}
    </section>
  );
}

export function VisionSettings({
  s,
  refresh,
}: {
  s: State;
  refresh: () => Promise<void>;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  if (!s.supports_vision_policy) return null;
  const enabled = s.limited_vision_enabled !== false;
  async function toggle() {
    setSaving(true);
    setError("");
    try {
      await api("settings", { limited_vision_enabled: !enabled });
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }
  return (
    <section className="card pad parallel-settings">
      <header>
        <h2>有限视野实验</h2>
        <small>{enabled ? "可选用" : "已停止派发"}</small>
      </header>
      <div className="row">
        <button className="outline" disabled={saving} onClick={toggle}>
          {enabled ? "停止派发有限视野任务" : "允许派发有限视野任务"}
        </button>
        {error && <small role="alert">{error}</small>}
      </div>
      <small>
        新计划默认完整视野。停止派发后，有限视野任务保留原设置，已开始的体验可以继续，排队任务等重新启用。
      </small>
    </section>
  );
}

export function CreatePlan({
  s,
  project,
  close,
  save,
  copy,
}: { s: State; project: Project; copy?: Plan } & Base) {
  const [key] = useState(id);
  const [selected, set] = useState<string[]>(
    copy?.players.map((p) => p.id) ?? s.players.slice(0, 2).map((p) => p.id),
  );
  const [mode, choose] = useState(copy?.mode || "natural");
  const [depth, level] = useState(copy?.depth || "初见");
  const [busy, load] = useState(false);
  const [resume, setResume] = useState(false);
  const devices = s.devices ?? [];
  const [place, setPlace] = useState(
    copy?.device === "any" || devices.some((d) => d.id === copy?.device)
      ? copy!.device!
      : "local",
  );
  const chosen = devices.find((d) => d.id === place);
  const [policy, setPolicy] = useState<PlayerPolicy>("feedback-v1");
  const playerPolicy = resume ? (copy?.player_policy ?? "classic") : policy;
  const [vision, setVision] = useState<VisionPolicy>("full");
  const visionPolicy = resume ? (copy?.vision_policy ?? "full") : vision;
  const limited = isLimited(visionPolicy);
  const [measured, setMeasured] = useState(!!copy?.habits);
  const habits = resume
    ? copy?.habits
    : measured && s.habits_capability
      ? "observed-v1"
      : undefined;
  const incompatible =
    !resume &&
    chosen?.online &&
    ((habits && !chosen.capabilities?.includes(s.habits_capability!)) ||
      (limited &&
        (!chosen.capabilities?.includes(visionPolicy) ||
          (playerPolicy === "feedback-v1" &&
            !!s.personal_feedback_capability &&
            !chosen.capabilities.includes(s.personal_feedback_capability)))));
  const disabledVision = limited && s.limited_vision_enabled === false;
  const [timeLimit, setTimeLimit] = useState({
    unlimited: copy?.unlimited_time ?? false,
    value: String(copy?.minutes ?? ""),
  });
  const [stepLimit, setStepLimit] = useState({
    unlimited: copy?.steps == null,
    value: String(copy?.steps ?? 12),
  });
  const old =
    copy?.mode === "natural" && copy.build.revision === project.revision
      ? s.tasks.filter(
          (t) =>
            t.plan === copy.id &&
            t.state === "done" &&
            !elsewhere(t) &&
            t.seconds < t.player.session * 60 &&
            !s.tasks.some(
              (v) =>
                v.parent === t.id &&
                (v.state !== "cancelled" || v.events.length > t.events.length),
            ),
        )
      : [];
  const profiles = resume ? old.map((t) => t.player) : s.players;
  const choices = profiles.filter((p) => selected.includes(p.id));
  const publish = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const d = new FormData(e.currentTarget);
    load(true);
    try {
      await save("plans/" + key + "/publish", {
        project: project.id,
        project_revision: project.revision,
        players: choices,
        title: d.get("name"),
        source: resume ? copy?.id : null,
        player_policy: s.supports_player_policy ? playerPolicy : undefined,
        vision_policy: s.supports_vision_policy ? visionPolicy : undefined,
        allow_look: resume ? copy?.allow_look : undefined,
        habits,
        device: resume || place === "local" ? undefined : place,
        unlimited_time: !resume && timeLimit.unlimited ? true : undefined,
        minutes: d.get("minutes") ? Number(d.get("minutes")) : null,
        steps: d.get("steps") ? Number(d.get("steps")) : null,
        mode: resume ? "natural" : mode,
        depth,
        goal: d.get("goal") || "",
        question: d.get("question"),
      });
    } finally {
      load(false);
    }
  };
  const ok = project.safe && project.policy !== "private";
  const needsRestart =
    !resume && timeLimit.unlimited && !s.supports_unlimited_time;
  return (
    <Dialog title={copy ? "复用体验计划" : "新建体验计划"} close={close}>
      <form onSubmit={publish}>
        <div className="fields">
          <label>
            计划名称
            <input
              name="name"
              required
              maxLength={48}
              defaultValue={
                copy
                  ? copy.title.slice(0, 43) + " 复测"
                  : project.name + " · 首次体验"
              }
            />
          </label>
          {copy && (
            <label>
              开始方式
              <select
                value={resume ? "resume" : "new"}
                onChange={(e) => {
                  const on = e.target.value === "resume";
                  setResume(on);
                  set(
                    on
                      ? old.map((t) => t.player.id)
                      : copy.players.map((p) => p.id),
                  );
                  if (on) choose("natural");
                }}
              >
                <option value="new">全新存档 · 重新体验</option>
                <option value="resume" disabled={!old.length}>
                  {old.length
                    ? "沿用原存档与记忆 · 补足档案时长"
                    : "目前没有可续玩的存档"}
                </option>
              </select>
            </label>
          )}
          <div className="form-label">
            选择 AI 玩家
            <small>
              已选 {choices.length} 人 ·{" "}
              {chosen?.max_parallel
                ? chosen.name + "最多 " + chosen.max_parallel + " 人同时运行"
                : s.max_parallel
                  ? "工作台所在电脑最多 " + s.max_parallel + " 人同时运行"
                  : "当前后台串行运行"}
            </small>
          </div>
          <div className="choose">
            {profiles.map((p) => (
              <button
                type="button"
                key={p.id}
                className={selected.includes(p.id) ? "picked" : ""}
                onClick={() =>
                  set(
                    selected.includes(p.id)
                      ? selected.filter((v) => v !== p.id)
                      : [...selected, p.id],
                  )
                }
              >
                <Avatar p={p} size={32} />
                <div>
                  <b>{p.name}</b>
                  <small>
                    {p.archetype} ·{" "}
                    {resume
                      ? "剩 " +
                        duration(
                          Math.ceil(
                            p.session * 60 -
                              (old.find((t) => t.player.id === p.id)?.seconds ||
                                0),
                          ),
                        )
                      : timeLimit.unlimited
                        ? "不限时"
                        : p.session + " 分钟"}
                  </small>
                </div>
                {selected.includes(p.id) && <Check />}
              </button>
            ))}
          </div>
          {devices.length > 0 && !resume && (
            <label>
              在哪里运行
              <select value={place} onChange={(e) => setPlace(e.target.value)}>
                <option value="local">工作台所在电脑</option>
                {devices.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name}
                    {d.online ? "" : "（离线）"}
                  </option>
                ))}
                <option value="any">任意空闲设备</option>
              </select>
              <small>
                {place === "local"
                  ? "使用工作台所在电脑的模型登录和浏览器。"
                  : place === "any"
                    ? "包括工作台所在电脑，谁先空闲谁执行，消耗它自己的模型额度。"
                    : chosen?.online
                      ? `使用这台设备的 ${chosen.provider === "claude" ? "Claude" : "Codex"}，消耗它自己的额度。`
                      : "设备离线，任务会排队，连上后开始。"}
              </small>
            </label>
          )}
          <div className="pair">
            <label>
              体验模式
              <select
                disabled={resume}
                value={mode}
                onChange={(e) => choose(e.target.value)}
              >
                <option value="natural">自然游玩</option>
                <option value="target">指定目标</option>
              </select>
            </label>
            <label>
              期望深度
              <select value={depth} onChange={(e) => level(e.target.value)}>
                {["初见", "完整循环", "策略探索", "长期体验"].map((x) => (
                  <option key={x}>{x}</option>
                ))}
              </select>
            </label>
          </div>
          <div className="pair">
            {s.supports_player_policy && (
              <label>
                玩家策略
                <select
                  aria-label="玩家策略"
                  disabled={resume}
                  value={playerPolicy}
                  onChange={(e) => setPolicy(e.target.value as PlayerPolicy)}
                >
                  <option value="feedback-v1">反馈与记忆增强</option>
                  <option value="classic">经典策略</option>
                </select>
                <small>
                  {resume
                    ? "原档续玩沿用发布时的策略与个人记忆。"
                    : playerPolicy === "feedback-v1"
                      ? "玩家会在下一步核对预期，记住线索，也可以修正自己的理解。"
                      : "保留原来的行动方式，按固定间隔提取历史记忆。"}
                </small>
              </label>
            )}
            {s.habits_capability && (
              <label>
                操作节奏
                <select
                  aria-label="操作节奏"
                  disabled={resume}
                  value={habits ? "observed" : "steady"}
                  onChange={(e) => setMeasured(e.target.value === "observed")}
                >
                  <option value="steady">固定节奏</option>
                  <option value="observed">真人节奏（实验）</option>
                </select>
                <small>
                  {habits
                    ? "快慢参照两位真人的点击间隔，引导只当作建议。同样时长会多走很多步，花费更高。"
                    : "每次操作都算四秒左右。"}
                </small>
              </label>
            )}
            {s.supports_vision_policy && (
              <label>
                视觉感知
                <select
                  aria-label="视觉感知"
                  disabled={resume}
                  value={visionPolicy}
                  onChange={(e) => setVision(e.target.value as VisionPolicy)}
                >
                  <option value="full">完整视野</option>
                  <option
                    value="limited-v1"
                    disabled={s.limited_vision_enabled === false}
                  >
                    有限视野（实验）
                  </option>
                  <option
                    value="limited-v2"
                    disabled={s.limited_vision_enabled === false}
                  >
                    有限视野 · 有余光（实验）
                  </option>
                </select>
                <small>
                  {resume
                    ? "续玩保留原视野和再看设置，重新观察当前画面。"
                    : s.limited_vision_enabled === false
                      ? "有限视野已停止派发。"
                      : limited
                        ? `${visionPolicy === "limited-v2" ? "离视线越远越模糊，字认不清，按钮的框和位置还在。" : "周边只剩色块。"}可主动再看，每次用 1 次决策，暂计 0.33 秒。`
                        : "玩家看到完整脱敏画面。每人只试玩一次。"}
                </small>
              </label>
            )}
          </div>
          {incompatible && (
            <small className="danger" role="alert">
              所选设备不支持当前视野、节奏或反馈版本，请更新设备或改选其他设备。
            </small>
          )}
          {disabledVision && (
            <small className="danger" role="alert">
              请在设置中恢复有限视野派发后再发布。
            </small>
          )}
          {mode === "target" && (
            <label>
              玩家可见目标
              <input
                required
                name="goal"
                placeholder="如：完成第一次挑战"
                defaultValue={copy?.goal}
              />
            </label>
          )}
          <label>
            研究问题 <small>仅分析师可见</small>
            <input
              name="question"
              placeholder="例如，新手在什么环节容易迷失方向？"
              maxLength={500}
              defaultValue={copy?.question}
            />
          </label>
          {resume ? (
            <p className="muted">
              沿用原档案和游戏进度，累计已玩时间。不限步数，记录退出意愿并继续体验到档案时长。原报告单独保留。
            </p>
          ) : (
            <div>
              <div className="pair plan-limits">
                <PlanLimit
                  name="minutes"
                  limit={timeLimit}
                  onChange={setTimeLimit}
                />
                <PlanLimit
                  name="steps"
                  limit={stepLimit}
                  onChange={setStepLimit}
                />
              </div>
              <small className="limit-hint" aria-live="polite">
                {!timeLimit.unlimited
                  ? "时间留空时按各自档案时长，填写后取两者中较短的时间。"
                  : !stepLimit.unlimited
                    ? "不受档案时长限制，达到决策次数上限时自动结束。"
                    : mode === "target"
                      ? "即使未达成目标，AI 玩家也可自主结束。你也可以在工作台取消任务。"
                      : "AI 玩家可自主结束体验，你也可以在工作台取消任务。"}{" "}
                被拦截的操作消耗一次决策，不计实际输入。
                {timeLimit.unlimited &&
                  stepLimit.unlimited &&
                  "两项均不限时，连续三次被拦截将暂停。"}
              </small>
              {needsRestart && (
                <small className="danger" role="alert">
                  当前后台版本不支持不限时。请在工作台空闲时双击 Start.cmd
                  自动重启。
                </small>
              )}
            </div>
          )}
          <aside className="hint">
            <ShieldCheck />
            {ok
              ? project.name +
                " · " +
                project.version +
                "。每名玩家使用独立会话。按项目策略将必要画面与摘要发送至订阅模型。"
              : "当前项目禁止外发，或未确认支付隔离。请先检查项目设置。"}
          </aside>
        </div>
        <Footer
          close={close}
          disabled={
            !ok ||
            busy ||
            !choices.length ||
            needsRestart ||
            disabledVision ||
            incompatible
          }
          submit="开始体验"
        />
      </form>
    </Dialog>
  );
}
export function EditPlayer({
  p,
  project,
  close,
  save,
}: { p?: Player; project: Project } & Base) {
  const [a, set] = useState<Player>(
    p || {
      id: id(),
      name: "",
      archetype: "自定义玩家",
      experience: "第一次接触本作",
      motivation: "",
      style: "",
      avatar: 5,
      patience: 50,
      reading: 50,
      strategy: 50,
      spend: 0,
      session: 15,
      version: 1,
    },
  );
  const [busy, load] = useState(false),
    [error, msg] = useState(""),
    [text, write] = useState("");
  const parse = async () => {
    load(true);
    msg("");
    try {
      const draft = await api<Player>("players/parse", {
        project: project.id,
        description: text,
      });
      set({ ...draft, id: a.id, version: a.version, avatar: a.avatar });
    } catch (e) {
      msg(String(e));
    } finally {
      load(false);
    }
  };
  return (
    <Dialog title={p ? "编辑玩家档案" : "创建 AI 玩家"} close={close}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          save("players", { ...a, project: project.id });
        }}
      >
        <div className="fields">
          <label>
            用一句话生成档案 <small>仅发送这段描述，请勿填写隐私信息</small>
          </label>
          <div className="row">
            <input
              placeholder="如：午休玩十分钟，喜欢收集，不爱看教程"
              value={text}
              maxLength={400}
              onChange={(e) => write(e.target.value)}
            />
            <button
              type="button"
              className="outline"
              disabled={
                busy ||
                text.trim().length < 2 ||
                project.policy === "private" ||
                !project.safe
              }
              onClick={parse}
            >
              {busy ? <LoaderCircle className="spin" /> : <Wand2 />}生成预览
            </button>
          </div>
          {error && <p className="danger">{error}</p>}
          <div className="row">
            {Array.from({ length: 6 }, (_, avatar) => (
              <button
                key={avatar}
                type="button"
                className={
                  "portrait " + (a.avatar === avatar ? "selected" : "")
                }
                onClick={() => set({ ...a, avatar })}
              >
                <Avatar p={{ ...a, avatar }} />
              </button>
            ))}
          </div>
          <div className="pair">
            {(
              [
                ["name", "昵称"],
                ["archetype", "玩家类型"],
                ["experience", "游戏阅历"],
                ["motivation", "核心动机"],
              ] as const
            ).map(([k, title]) => (
              <label key={k}>
                {title}
                <input
                  required
                  value={a[k]}
                  maxLength={["name", "archetype"].includes(k) ? 48 : 600}
                  onChange={(e) => set({ ...a, [k]: e.target.value })}
                />
              </label>
            ))}
          </div>
          <label>
            偏好与约束
            <input
              value={a.style}
              placeholder="喜欢探索，重视操作反馈…"
              onChange={(e) => set({ ...a, style: e.target.value })}
            />
          </label>
          {(
            [
              ["reading", "阅读意愿"],
              ["patience", "耐心"],
              ["strategy", "策略倾向"],
            ] as const
          ).map(([k, l]) => (
            <div key={k} className="row">
              <span>{l}</span>
              <input
                aria-label={l}
                type="range"
                min={0}
                max={100}
                value={a[k]}
                onChange={(e) => set({ ...a, [k]: Number(e.target.value) })}
              />
              <b>{a[k]}</b>
            </div>
          ))}
          <div className="pair">
            <label>
              单次游玩（分钟）
              <input
                type="number"
                required
                value={a.session}
                min={1}
                max={240}
                onChange={(e) => set({ ...a, session: +e.target.value })}
              />
            </label>
            <label>
              模拟月消费（元）
              <input
                type="number"
                value={a.spend}
                min={0}
                onChange={(e) => set({ ...a, spend: +e.target.value })}
              />
            </label>
          </div>
          <small>保存后仅影响新计划。已有玩家的记忆和体验记录保持独立。</small>
        </div>
        <Footer close={close} submit="保存档案" disabled={busy} />
      </form>
    </Dialog>
  );
}
export function EditProject({ p, save, close }: { p?: Project } & Base) {
  const [a, set] = useState<Project>(
    p || {
      name: "",
      url: "",
      version: "Web 1.0",
      id: id(),
      revision: 0,
      policy: "private",
      masks: [],
      safe: false,
      width: 440,
      height: 820,
    },
  );
  const [mask, value] = useState(a.masks.map((v) => v.join(",")).join("\n"));
  return (
    <Dialog title={p ? "项目设置" : "新建游戏项目"} close={close}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          save("projects", {
            ...a,
            masks: mask.trim()
              ? mask
                  .trim()
                  .split("\n")
                  .map((s) => s.split(/[,，]/).map(Number))
              : [],
          });
        }}
      >
        <div className="fields">
          <div className="pair">
            <label>
              游戏名称
              <input
                value={a.name}
                required
                maxLength={48}
                onChange={(e) => set({ ...a, name: e.target.value })}
              />
            </label>
            <label>
              版本标识
              <input
                value={a.version}
                required
                onChange={(e) => set({ ...a, version: e.target.value })}
              />
            </label>
          </div>
          <label>
            Web 游戏入口
            <input
              value={a.url}
              type="url"
              required
              placeholder="https://…"
              onChange={(e) => set({ ...a, url: e.target.value, safe: false })}
            />
          </label>
          <div className="pair">
            {(["width", "height"] as const).map((k) => (
              <label key={k}>
                视口{k === "width" ? "宽度" : "高度"}（px）
                <input
                  type="number"
                  required
                  min={k === "width" ? 320 : 360}
                  max={k === "width" ? 1440 : 1000}
                  value={a[k]}
                  onChange={(e) => set({ ...a, [k]: Number(e.target.value) })}
                />
              </label>
            ))}
          </div>
          <label>
            项目数据策略
            <select
              value={a.policy}
              onChange={(e) =>
                set({ ...a, policy: e.target.value as Project["policy"] })
              }
            >
              <option value="private">保密级 · 禁止云端推理</option>
              <option value="internal">内部级 · 仅发送指定遮罩后的画面</option>
              <option value="public">公开级 · 允许必要游戏帧及摘要</option>
            </select>
          </label>
          <label>
            额外遮罩区域 <small>左、上、右、下用 0~1 比例，每行一个矩形</small>
            <textarea
              required={a.policy === "internal"}
              value={mask}
              placeholder="0,0,0.3,0.1"
              onChange={(e) => value(e.target.value)}
            />
          </label>
          <label className="safe">
            <input
              type="checkbox"
              checked={a.safe}
              onChange={(e) => set({ ...a, safe: e.target.checked })}
            />
            我已确认游戏获准测试、无真实扣款风险，且允许按以上策略处理数据。
          </label>
          <aside className="hint">
            <ShieldCheck />
            请勿使用个人账号或在游戏中输入敏感信息。画面存档保留在工作台和执行设备上。修改项目会停止该项目未结束的任务。
          </aside>
        </div>
        <Footer close={close} submit="保存项目" />
      </form>
    </Dialog>
  );
}
