import { useEffect, type ReactNode } from "react";
import {
  X,
  Plus,
  LoaderCircle,
  Play,
  Pause,
  Square,
  Check,
  CircleAlert,
  Clock3,
} from "lucide-react";
import { Task, Player, label, terminal } from "./types";

export function Avatar({ p, size = 38 }: { p: Player; size?: number }) {
  const i = p.avatar % 6;
  const [bg, hair, cloth] = [
    ["#fde1c5", "#7e422d", "#f17d3c"],
    ["#d6dffc", "#2c375e", "#4864dd"],
    ["#ffe3e8", "#b94c61", "#e77b94"],
    ["#beebe0", "#24434c", "#209e90"],
    ["#e5dcff", "#544064", "#8360e6"],
    ["#fff2b8", "#664533", "#eea713"],
  ][i];
  return (
    <svg
      role="img"
      aria-label={p.name}
      width={size}
      height={size}
      viewBox="0 0 48 48"
      className="avatar"
    >
      <rect width="48" height="48" fill={bg} />
      <path d="M7 50Q8 36 24 35T41 50" fill={cloth} />
      {i === 2 && (
        <path d="M4 34Q2 12 12 10L37 11Q47 18 43 39L29 33H12Z" fill={hair} />
      )}
      <rect x="19" y="31" width="10" height="10" rx="4" fill="#ecac80" />
      <path d="M9 18Q10 6 24 7T39 18V24Q40 35 24 37Q8 35 9 22" fill="#ffd3aa" />
      <path
        d={
          [
            "M8 24Q2 12 14 8Q24 0 36 9L40 5Q46 17 38 22L30 14Q20 21 13 18L10 25",
            "M9 25L6 11L10 12Q19 -1 37 8L42 14L39 25L35 19Q28 13 22 15L23 18L13 15L10 25",
            "M8 24Q5 4 24 5T40 23L34 19L32 12L30 19H13L10 25",
            "M7 25Q5 5 23 5T40 24L32 16L22 11Q18 18 12 20V26",
            "M8 26L5 14L11 7L17 8L21 3L36 8L42 15L38 24L34 16L24 12L12 19L10 25",
            "M7 23Q2 5 26 5T41 25L32 15L24 19L20 15L11 22",
          ][i]
        }
        fill={hair}
      />
      <g fill="#33273b">
        <ellipse cx="17" cy="24" rx="1.65" ry="2.25" />
        <ellipse cx="31" cy="24" rx="1.65" ry="2.25" />
      </g>
      <path
        d="M21 30Q24 33 27 30"
        fill="none"
        stroke="#a04d3d"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
      {(i === 1 || i === 4) && (
        <g stroke="#2d2f44" strokeWidth="1.4" fill="none">
          <circle cx="17" cy="24" r="5" />
          <circle cx="31" cy="24" r="5" />
          <path d="M22 24h4" />
        </g>
      )}
      {i === 3 && (
        <path d="M4 15L7 17L10 14" stroke="#fda937" strokeWidth="3" />
      )}
    </svg>
  );
}
export function Badge({ t }: { t: Task }) {
  const Icon = terminal(t)
    ? Check
    : t.state === "blocked"
      ? CircleAlert
      : t.state === "running"
        ? LoaderCircle
        : Clock3;
  return (
    <span className={"status " + t.state}>
      <Icon size={13} className={t.state === "running" ? "spin" : ""} />
      {label(t)}
    </span>
  );
}
export function Dialog({
  title,
  close,
  children,
}: {
  title: string;
  close: () => void;
  children: ReactNode;
}) {
  useEffect(() => {
    const esc = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [close]);
  return (
    <div
      className="shade"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) close();
      }}
    >
      <section
        role="dialog"
        aria-label={title}
        aria-modal="true"
        className="dialog"
      >
        <header>
          <h2>{title}</h2>
          <button aria-label="关闭" className="icon" onClick={close}>
            <X />
          </button>
        </header>
        {children}
      </section>
    </div>
  );
}
export function Empty({
  title,
  desc,
  on,
  cta,
}: {
  title: string;
  desc: string;
  on?: () => void;
  cta?: string;
}) {
  return (
    <article className="empty card">
      <img src="/mark.svg" alt="" width="54" />
      <h2>{title}</h2>
      <p>{desc}</p>
      {on && (
        <button className="primary" onClick={on}>
          <Plus />
          {cta || "新建计划"}
        </button>
      )}
    </article>
  );
}
export function Controls({
  t,
  control,
}: {
  t: Task;
  control: (t: Task, verb: string) => void;
}) {
  if (terminal(t)) return null;
  const paused = ["paused", "blocked"].includes(t.state);
  return (
    <div className="buttons">
      <button
        className="outline small"
        disabled={["pausing", "cancelling"].includes(t.state)}
        onClick={() => control(t, paused ? "resume" : "pause")}
      >
        {paused ? <Play /> : <Pause />}
        {paused ? "恢复" : "暂停"}
      </button>
      <button
        className="icon danger"
        title="取消任务"
        onClick={() => control(t, "cancel")}
      >
        <Square size={14} />
      </button>
    </div>
  );
}
