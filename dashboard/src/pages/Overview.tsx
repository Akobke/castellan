import { useState } from "react";
import { ago, api, bytes, span, useApi, type Row } from "../api";
import { Logo } from "../Logo";
import { Approvals } from "./Approvals";
import { Empty, Loading, Meter, Page, Problem, Section, State, Status, Text, useActions } from "../ui";

export function TaskLine({ t }: { t: Row }) {
  return <a className="line" href={`#/tasks/${t.id}`}><State state={t.state} reason={t.wait_reason} /><span className="grow clip">{t.title}</span>
    <span className="hint wide">{t.model_used}</span><span className="hint">{ago(t.updated)}</span></a>;
}

function Days({ rows }: { rows: Row[] }) {
  const [at, setAt] = useState<number>();
  const days = [...Array(14)].map((_, i) => {
    const d = new Date(); d.setDate(d.getDate() - 13 + i);
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    const r = rows.find((x) => x.day === key);
    return { d, done: r?.completed ?? 0, failed: r?.failed ?? 0 };
  });
  const top = Math.max(4, ...days.map((x) => x.done + x.failed));
  const total = days.reduce((a, x) => [a[0] + x.done, a[1] + x.failed], [0, 0]);
  const shown = at === undefined ? undefined : days[at];
  const label = (d: Date) => d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
  return <figure className="days">
    <figcaption><span><i className="key good" />Completed {shown ? shown.done : total[0]}</span><span><i className="key bad" />Failed {shown ? shown.failed : total[1]}</span>
      <span className="hint">{shown ? label(shown.d) : "last 14 days"}</span></figcaption>
    <div className="bars" onMouseLeave={() => setAt(undefined)}>{days.map((x, i) =>
      <div key={i} tabIndex={0} role="img" aria-label={`${label(x.d)}: ${x.done} completed, ${x.failed} failed`} className={at === i ? "day on" : "day"}
        onMouseEnter={() => setAt(i)} onFocus={() => setAt(i)} onBlur={() => setAt(undefined)}>
        {x.failed > 0 && <div className="bar bad" style={{ height: `${(x.failed / top) * 100}%` }} />}
        {x.done > 0 && <div className="bar good" style={{ height: `${(x.done / top) * 100}%` }} />}</div>)}</div>
    <div className="axis hint"><span>{label(days[0].d)}</span><span>Today</span></div>
  </figure>;
}

export function Overview() {
  const { data, error, reload } = useApi("overview", ["task.state", "heartbeat", "settings", "approval"], 15);
  const { run } = useActions();
  const [text, setText] = useState("");
  if (!data) return <Page title="Overview"><Loading error={error} /></Page>;
  const s = data.system, asking = data.active.filter((t: Row) => t.wait_reason === "question");
  const roots = data.active.filter((t: Row) => !t.parent_id);
  const down = data.providers.filter((p: Row) => !p.ok && p.kind !== "disabled");
  return <Page title="Overview">
    <Logo />
    <form className="ask" onSubmit={async (e) => {
      e.preventDefault();
      if (await run(() => api("tasks", "POST", { objective: text }), "Task started")) setText("");
    }}><input aria-label="New task" placeholder="Give the agent something to do" value={text} onChange={(e) => setText(e.target.value)} /><button className="primary" disabled={!text.trim()}>Start task</button></form>

    {data.problems.length > 0 && <Problem>{`A configuration file has a mistake. The last working version stays in use.\n${data.problems.map((p: Row) => `${p.file}: ${p.message}`).join("\n")}`}</Problem>}
    <Approvals items={data.approvals} onChange={reload} />
    {asking.map((t: Row) => <a key={t.id} className="callout" href={`#/tasks/${t.id}`}><strong>{t.title}</strong><Text>{t.question}</Text><span>Answer it</span></a>)}

    <div className="split">
      <Section title={roots.length ? `Working on ${roots.length} ${roots.length === 1 ? "task" : "tasks"}` : "Nothing running"} aside={<a href="#/tasks">All tasks</a>}>
        {roots.length ? <div className="lines">{roots.map((t: Row) => <TaskLine key={t.id} t={t} />)}</div> : <Empty>Tasks you start here, in Discord or on a schedule appear here while they run.</Empty>}
        <Days rows={data.daily} />
      </Section>
      <Section title="Host" aside={<a href="#/system">Details</a>}>
        <Meter label="Processor" percent={s.cpu} detail={`${s.cores} cores, load ${s.load.toFixed(1)}`} />
        <Meter label="Memory" percent={s.memory} detail={`${bytes(s.memory_used)} of ${bytes(s.memory_total)}`} />
        <Meter label="Disk" percent={s.disk} detail={`${bytes(s.disk_used)} of ${bytes(s.disk_total)}`} />
        <dl className="facts"><dt>Agent running for</dt><dd>{span(s.uptime)}</dd><dt>Last heartbeat</dt><dd>{ago(data.heartbeat?.at)}</dd></dl>
      </Section>
    </div>

    <div className="split">
      <Section title="Recent actions" aside={<a href="#/logs">Logs</a>}>
        {data.activity.length ? <div className="lines">{data.activity.map((a: Row, i: number) =>
          <a className="line" key={i} href={a.task_id ? `#/tasks/${a.task_id}` : "#/logs"}><Status ok={!!a.ok}>{a.tool}</Status><code className="grow clip">{a.args}</code><span className="hint">{ago(a.created)}</span></a>)}</div>
          : <Empty>Every command and tool call is recorded here.</Empty>}
      </Section>
      <Section title={down.length ? "Models need attention" : "Models"} aside={<a href="#/models">Choose model</a>}>
        <div className="lines">{data.providers.filter((p: Row) => p.name !== "local").map((p: Row) =>
          <div className="line top" key={p.name}><Status ok={p.ok} off={p.kind === "disabled"}>{p.name}</Status><span className="grow hint">{p.detail}</span></div>)}
          <div className="line top"><Status ok={data.discord.startsWith("connected")} off={/disabled|needs|not started/.test(data.discord)}>discord</Status><span className="grow hint">{data.discord}</span></div></div>
      </Section>
    </div>
  </Page>;
}
