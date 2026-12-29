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
export type Plan = {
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
  source?: string | null;
  question: string;
  players: Player[];
  goal: string;
};
export type EventRow = {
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
  progress?: string;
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
  findings: (Finding & { player: string; task: string })[];
};
export type State = {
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
export const timeProgress = (t: Task) =>
  duration(t.seconds) +
  (t.minutes === null ? " · 不限时" : " / " + t.minutes + " 分钟");
export const stepProgress = (t: Task) =>
  t.events.length + (t.max_steps === null ? "" : " / " + t.max_steps) + " 步";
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
  (steps === null ? "不限步数" : "最多 " + steps + " 步");
export const id = () => crypto.randomUUID().slice(0, 12);
export async function api<T>(route: string, body?: unknown): Promise<T> {
  const res = await fetch("/v1/" + route, {
    method: body ? "POST" : "GET",
    headers: { "Content-Type": "application/json", "X-Workbench": "local" },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw Error(err.detail || "工作台服务暂时不可用");
  }
  return res.json();
}
