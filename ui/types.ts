export type Player = {
  project?: string;
  id: string;
  name: string;
  avatar: number;
  archetype: string;
  experience: string;
  motivation: string;
  strategy: number;
  reading: number;
  patience: number;
  session: number;
  spend: number;
  style: string;
  version: number;
};
export type Project = {
  name: string;
  id: string;
  version: string;
  url: string;
  safe: boolean;
  policy: "private" | "internal" | "public";
  masks: number[][];
  width: number;
  height: number;
  revision: number;
};
export type PlayerPolicy = "classic" | "feedback-v1";
export type VisionPolicy = "full" | "limited-v1" | "limited-v2";
export const isLimited = (policy?: VisionPolicy) =>
  policy === "limited-v1" || policy === "limited-v2";
export const visionName = (plan: {
  vision_policy?: VisionPolicy;
  allow_look?: boolean;
  habits?: string;
}) =>
  (isLimited(plan.vision_policy)
    ? (plan.vision_policy === "limited-v2" ? "有限视野（有余光）" : "有限视野") +
      (plan.allow_look === false ? " · 关闭再看" : " · 可再看")
    : "完整视野") + (plan.habits ? " · 真人节奏" : "");
export const policyName = (policy?: PlayerPolicy) =>
  policy === "feedback-v1" ? "反馈与记忆增强" : "经典策略";
export type Plan = {
  habits?: string;
  player_policy?: PlayerPolicy;
  vision_policy?: VisionPolicy;
  allow_look?: boolean;
  id: string;
  title: string;
  project: string;
  build: Project;
  depth: string;
  mode: string;
  created: number;
  minutes: number | null;
  unlimited_time?: boolean;
  steps: number | null;
  device?: string;
  source?: string | null;
  question: string;
  players: Player[];
  goal: string;
};
type Timing = Record<
  | "capture"
  | "inference"
  | "preflight"
  | "execution"
  | "settle"
  | "readback"
  | "simulated",
  number | null
>;
type Segment = {
  decisions?: number;
  looks?: number;
  first_click?: {
    seq: number;
    x: number;
    y: number;
    outside_clear?: boolean | null;
  } | null;
  first_intent_point?: { x: number; y: number } | null;
  feedback?: {
    opportunities: number;
    assessed: number;
    met: number;
    unmet: number;
    unknown: number;
  };
  first_intent: number | null;
  seconds: number;
  steps: number;
  inputs: number;
  forced: number;
  timing_ms: Timing;
  skipped_count: number;
  skipped_ms: number;
  stale_count: number;
  stale_ms: number;
  cutoff_ms: number;
  interval_ms: number | null;
};
export type EvidenceRow = {
  event: number;
  text_sent: boolean;
  before_sent: boolean;
  after_sent: boolean;
  files_present: boolean;
  review_status: "legacy" | "paired" | "partial" | "omitted" | "missing";
};
export type ViewStatus =
  | "ready"
  | "pending"
  | "missing"
  | "disabled"
  | "waiting";
export type DecisionFrame = {
  decision?: number;
  view_status?: ViewStatus;
  vision?: {
    attempt: number;
    before: string;
    file: string;
    size: [number, number];
    regions: [number, number, number, number][];
  };
};
export type Rejected = DecisionFrame & {
  kind: string;
  reason: string;
  attempt: number;
  x: number;
  y: number;
  end_x?: number;
  end_y?: number;
};
export type EventRow = DecisionFrame & {
  id: string;
  seq: number;
  time: number;
  elapsed: number;
  label: string;
  observation: string;
  expected: string;
  reason: string;
  diary: string;
  issue: string;
  last_result?: string;
  gain?: string;
  emotion: string;
  memory: string;
  kind: string;
  before: string;
  after: string;
  x: number;
  y: number;
  end_x: number;
  end_y: number;
  changed: boolean;
  played?: number;
  outside_clear?: boolean;
  scene?: string;
  requested_kind?: string;
  forced_continue?: boolean;
  forced_reason?: string;
  input_sent?: boolean;
  exit_intent?: boolean;
  timing_ms?: Timing;
  assessment?:
    | "not_applicable"
    | "assessed"
    | "unassessed_terminal"
    | "discontinuous"
    | "pending"
    | "legacy";
  feedback?: {
    event: number;
    event_id: string;
    result: "met" | "unmet" | "unknown";
    progress: "closer" | "setback" | "same" | "unknown";
    evidence: string;
  };
  memory_status?: "supported" | "hypothesis" | "questioned" | "goal";
  memory_version?: number;
  memory_revises?: number;
  memory_used?: number;
  recalled?: number[];
};
export type Finding = {
  title: string;
  severity: string;
  evidence: string;
  inference: string;
  alternative: string;
  impact: string;
  suggestion: string;
  retest: string;
  event: number;
};
export type Score = {
  name: string;
  reason: string;
  event: number;
  score: number;
};
export type Report = {
  summary: string;
  findings: Finding[];
  scores: Score[];
  coverage: string;
  goal_met: boolean;
  unrated: string[];
  missing: number[];
  reviewed?: number[];
  evidence?: EvidenceRow[];
};
export type Patience = {
  max: number;
  left: number;
  leave: number | null;
  steps: {
    seq: number;
    left: number;
    changes: { points: number; reason: string }[];
  }[];
  others: { name: string; leave: number | null }[];
};
export type Task = {
  habits?: string;
  player_policy?: PlayerPolicy;
  feedback_source?: string;
  vision_policy?: VisionPolicy;
  allow_look?: boolean;
  view_status?: ViewStatus;
  rejections?: Rejected[];
  unused_views?: DecisionFrame[];
  segment?: Segment;
  id: string;
  plan: string;
  build: Project;
  project: string;
  events: EventRow[];
  model: string;
  state: string;
  phase: string;
  message: string;
  player: Player;
  seconds: number;
  wall?: number;
  target?: string;
  runner?: string | null;
  device?: string | null;
  patience: Patience;
  preview: string | null;
  created: number;
  updated: number;
  observed?: number;
  report: Report | null;
  max_steps: number | null;
  parent?: string;
  prior_steps?: number;
  prior_seconds?: number;
  minutes: number | null;
  finish: string;
  cause: string;
  first_intent: number | null;
  next?: number;
};
export type Compare = {
  grouping?: {
    state:
      | "pending"
      | "waiting"
      | "manual"
      | "running"
      | "ready"
      | "failed"
      | "skipped";
    message?: string;
    groups?: { title: string; members: number[] }[];
  };
  repetitions: { player: string; task: string; start: number; end: number }[];
  count: number;
  total: number;
  scores: {
    name: string;
    n: number;
    mean: number;
    missing: number;
    entries: (Score & { player: string; task: string })[];
  }[];
  intentions: number;
  first_clicks?: {
    inside: number;
    outside: number;
    none: number;
    unknown: number;
    full: number;
  };
  observed?: number;
  findings: (Finding & { player: string; task: string })[];
};
export type Device = {
  capabilities?: string[];
  id: string;
  name: string;
  online: boolean;
  last_seen?: number | null;
  provider?: "codex" | "claude";
  subscription?: string;
  budget_usd?: number | null;
  spent_usd?: number;
  max_parallel?: number;
  running?: number;
};
export type Lan = {
  open: boolean;
  error: string;
  address: string | null;
  password: boolean;
};
/** This computer's own seat in someone else's shared workbench. */
export type Membership = {
  joined: boolean;
  error: string;
  center?: string;
  connected?: boolean | null;
} & Partial<Device>;
export type RelayMessage = {
  id: string;
  seq: number;
  time: number;
  sender: string;
  sender_name: string;
  to: string;
  to_name: string;
  topic: string;
  text: string;
  kind: "ask" | "note" | "done";
  commit: string;
  files: { name: string; size: number }[];
};
export type RelayView = {
  paused: boolean;
  waiting: string[];
  messages: RelayMessage[];
  parties: { id: string; name: string; listening: boolean; read: number }[];
};
export type State = {
  membership?: Membership | null;
  local?: boolean;
  lan?: Lan;
  devices?: Device[];
  relay_waiting?: number;
  supports_player_policy?: boolean;
  supports_vision_policy?: boolean;
  personal_feedback_capability?: string;
  habits_capability?: string;
  limited_vision_enabled?: boolean;
  supports_unlimited_time?: boolean;
  max_parallel?: number;
  parallel_ceiling?: number;
  provider?: "codex" | "claude";
  budget_usd?: number | null;
  spent_usd?: number;
  audits?: Record<
    string,
    {
      id: string;
      time: number;
      kind: "decision" | "report" | "persona" | "grouping";
      revision: number;
      frames: number;
      model?: string;
      player_policy?: PlayerPolicy;
      result: string;
    }[]
  >;
  projects: Project[];
  plans: Plan[];
  players: Player[];
  subscription: string;
  model: string;
  tasks: Task[];
  dimensions: string[];
  comparisons: Record<string, Compare>;
};
/** Played by a paired device, or reserved for one. */
export const elsewhere = (t: Task) =>
  Boolean(t.runner) || !["local", "any"].includes(t.target ?? "local");
export const placeName = (t: Task, devices: Device[] = []) => {
  const key = t.runner ?? t.target ?? "local";
  if (key === "local") return "工作台所在电脑";
  if (key === "any") return t.device ? "工作台所在电脑" : "任意空闲设备";
  return devices.find((d) => d.id === key)?.name ?? "已移除的设备";
};
export const providerName = (s: State) =>
  s.provider === "claude" ? "Claude" : "Codex";
export const activity = (tasks: Task[]) => {
  const running = tasks.filter((t) => t.state === "running").length;
  const queued = tasks.filter((t) => t.state === "queued").length;
  return { running, queued };
};
export const names: Record<string, string> = {
  running: "体验中",
  queued: "排队中",
  paused: "已暂停",
  pausing: "暂停中",
  blocked: "需处理",
  cancelling: "取消中",
  cancelled: "已取消",
  waiting: "等待恢复",
  done: "已完成",
  failed: "执行失败",
};
export const label = (t: Task) =>
  t.state === "running" && t.phase === "analysis" ? "分析中" : names[t.state];
export const terminal = (t: Task) =>
  ["done", "cancelled", "failed"].includes(t.state);
export const time = (v: number) =>
  new Date(v * 1000).toLocaleTimeString("zh-CN", { hour12: false });
export const date = (v: number) =>
  new Date(v * 1000).toLocaleDateString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
  }) +
  " " +
  time(v).slice(0, 5);
export const duration = (v: number) =>
  Math.floor(v / 60) + ":" + String(Math.floor(v % 60)).padStart(2, "0");
export const segmentTime = (t: Task) =>
  t.segment?.seconds ?? t.seconds - (t.prior_seconds || 0);
export const segmentSteps = (t: Task) =>
  t.segment?.steps ?? t.events.length - (t.prior_steps || 0);
export const timeProgress = (t: Task) =>
  duration(t.seconds) +
  (t.minutes === null ? " · 不限时" : " / " + t.minutes + " 分钟");
export const stepProgress = (t: Task) =>
  (t.segment?.decisions ?? segmentSteps(t)) +
  (t.max_steps === null ? "" : " / " + t.max_steps) +
  " 次决策";
export const limitText = (
  minutes: number | null | "profile",
  steps: number | null,
) =>
  (minutes === "profile"
    ? "按档案时长"
    : minutes === null
      ? "不限时"
      : "最长 " + minutes + " 分钟") +
  " · " +
  (steps === null ? "不限决策次数" : "最多 " + steps + " 次决策");
// crypto.randomUUID is missing on a plain HTTP page opened from another computer.
export const id = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(6)), (v) =>
    v.toString(16).padStart(2, "0"),
  ).join("");
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}
export async function api<T>(route: string, body?: unknown): Promise<T> {
  const res = await fetch("/v1/" + route, {
    method: body ? "POST" : "GET",
    headers: { "Content-Type": "application/json", "X-Workbench": "local" },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new ApiError(
      typeof err.detail === "string"
        ? err.detail
        : "请求未成功，请检查输入或稍后重试",
      res.status,
    );
  }
  return res.json();
}
