import { FormEvent, useEffect, useRef, useState } from "react";
import { LoaderCircle, Paperclip, Pause, Play, Send } from "lucide-react";
import { api, date, id, RelayMessage, RelayView } from "./types";

const kinds = { ask: "请处理", done: "已完成", note: "仅告知" };

/** Whose turn it is, from the last message that wasn't only for information. */
function turn(messages: RelayMessage[]) {
  const last = messages.filter((m) => m.kind !== "note").pop();
  if (!last) return "仅告知";
  if (last.kind === "done") return "已完成";
  return last.to === "user" ? "等你决定" : "等待 " + last.to_name;
}

export function Relay() {
  const [view, store] = useState<RelayView>();
  const [error, notify] = useState("");
  const [busy, load] = useState(false);
  const [topic, choose] = useState("");
  const [fresh, start] = useState(false);
  const [title, name] = useState("");
  const [to, address] = useState("");
  const [text, write] = useState("");
  // Kept until it is accepted, so sending again after an error can't post twice.
  const [key, renew] = useState(id);
  const end = useRef<HTMLDivElement>(null);

  async function refresh() {
    try {
      store(await api<RelayView>("relay"));
    } catch {
      // The workbench page already says when the connection is lost.
    }
  }
  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, 2000);
    return () => clearInterval(timer);
  }, []);

  const messages = view?.messages ?? [];
  const topics = [...new Set([...messages].reverse().map((m) => m.topic))];
  const current = fresh
    ? ""
    : topics.includes(topic)
      ? topic
      : (topics[0] ?? "");
  const shown = messages.filter((m) => m.topic === current);
  const last = shown.at(-1)?.seq;
  useEffect(() => {
    // Newer Chrome returns a promise here, which React would take for a cleanup.
    end.current?.scrollIntoView({ block: "nearest" });
  }, [last]);
  if (!view) return null;

  const parties = view.parties;
  // Answer whoever spoke last, unless another is chosen.
  const speaker = [...shown].reverse().find((m) => m.sender !== "user")?.sender;
  const target =
    to || (parties.some((p) => p.id === speaker) ? speaker! : parties[0].id);

  async function act(route: string, body: object) {
    load(true);
    notify("");
    try {
      await api("relay/" + route, body);
      await refresh();
      return true;
    } catch (e) {
      notify((e as Error).message);
      return false;
    } finally {
      load(false);
    }
  }
  async function send(e: FormEvent) {
    e.preventDefault();
    const subject = current || title.trim();
    if (!(await act("send", { id: key, to: target, topic: subject, text })))
      return;
    renew(id());
    write("");
    name("");
    start(false);
    choose(subject);
  }
  const received = (m: RelayMessage) =>
    m.sender !== "user" || m.to === "all"
      ? ""
      : (parties.find((p) => p.id === m.to)?.read ?? 0) >= m.seq
        ? " · 对方已收到"
        : " · 等待接收";

  return (
    <>
      <section className="card pad relay-bar">
        {parties.map((p) => (
          <span key={p.id}>
            <i className={"dot " + (p.listening ? "running" : "")} />
            <b>{p.name}</b>
            <small>{p.listening ? "正在等消息" : "工作中或未监听"}</small>
          </span>
        ))}
        <button
          className="outline"
          disabled={busy}
          onClick={() => act("pause", { paused: !view.paused })}
        >
          {view.paused ? <Play /> : <Pause />}
          {view.paused ? "恢复往来" : "暂停往来"}
        </button>
      </section>
      {view.paused && (
        <aside className="notice warn">
          已暂停。两边不能互发消息，也收不到新消息，正在做的事不会被中断。
        </aside>
      )}
      <section className="card relay">
        <div className="tabs">
          {topics.map((t) => (
            <button
              key={t}
              className={t === current ? "on" : ""}
              onClick={() => {
                choose(t);
                start(false);
                address("");
              }}
            >
              {t} <em>{turn(messages.filter((m) => m.topic === t))}</em>
            </button>
          ))}
          <button
            className={current ? "" : "on"}
            onClick={() => {
              start(true);
              address("");
            }}
          >
            新话题
          </button>
        </div>
        {shown.length > 0 ? (
          <div className="relay-log" role="log" aria-label={current}>
            {shown.map((m) => (
              <article key={m.id} className={m.sender === "user" ? "mine" : ""}>
                <header>
                  <b>{m.sender_name}</b>
                  <small>
                    发给{m.to_name} · {kinds[m.kind]} · {date(m.time)}
                    {received(m)}
                  </small>
                </header>
                <p>{m.text}</p>
                {m.commit && <small>提交 {m.commit}</small>}
                {m.files.map((f) => (
                  <a
                    key={f.name}
                    className="link"
                    download
                    href={`/v1/relay/files/${m.id}/${encodeURIComponent(f.name)}`}
                  >
                    <Paperclip />
                    {f.name}（{Math.ceil(f.size / 1024)} KB）
                  </a>
                ))}
              </article>
            ))}
            <div ref={end} />
          </div>
        ) : (
          <p className="relay-empty">
            写下要做的事，对方监听时约两秒内就能收到。
            {parties.length < 2 &&
              "目前只有这台电脑，其他电脑可在项目设置里加入。"}
          </p>
        )}
        <form onSubmit={send}>
          {!current && (
            <input
              aria-label="话题"
              placeholder="话题，如「报告截图」"
              maxLength={60}
              required
              value={title}
              onChange={(e) => name(e.target.value)}
            />
          )}
          <textarea
            aria-label="消息"
            placeholder="写给对方的话"
            rows={3}
            maxLength={20000}
            required
            value={text}
            onChange={(e) => write(e.target.value)}
          />
          <footer>
            <label>
              发给
              <select value={target} onChange={(e) => address(e.target.value)}>
                {parties.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
                {parties.length > 1 && <option value="all">所有人</option>}
              </select>
            </label>
            <small className="danger" role="alert" hidden={!error}>
              {error}
            </small>
            <button className="primary" disabled={busy}>
              {busy ? <LoaderCircle className="spin" /> : <Send />}
              发送
            </button>
          </footer>
        </form>
      </section>
      <small className="muted">
        同一话题自动往返 3
        轮后会停下等你。合并、部署和花额度的试玩，仍需你在各自的会话里确认。
      </small>
    </>
  );
}
