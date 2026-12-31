import { useState } from "react";
import { ago, api, span, useApi, when, type Row } from "../api";
import { Dialog, Empty, Field, Loading, Page, Problem, Section, State, Status, Tabs, Text, useActions } from "../ui";
import { Attachment } from "./Chat";
import { TaskLine } from "./Overview";

const FILTERS = { "": "All", "pending,planning,running,delegated,waiting": "Open", completed: "Completed", failed: "Failed", cancelled: "Cancelled" };
const BOARD: [string, (t: Row) => boolean][] = [
  ["Queued", (t) => t.state === "pending"], ["In progress", (t) => ["planning", "running", "delegated"].includes(t.state)], ["Blocked", (t) => t.state === "waiting"],
  ["Completed", (t) => t.state === "completed"], ["Failed", (t) => t.state === "failed"]];

function NewTask({ onClose }: { onClose: () => void }) {
  const { run } = useActions();
  const models = useApi("models").data, roles = useApi("agents").data?.roles as Row[] | undefined, projects = useApi<Row[]>("projects").data;
  const [f, set] = useState({ objective: "", role: "general", model: "", priority: 5, project: "" });
  return <Dialog title="New task" onClose={onClose}><form onSubmit={async (e) => {
    e.preventDefault();
    await run(async () => { const t = await api("tasks", "POST", f); location.hash = `#/tasks/${t.id}`; });
  }}>
    <Field label="Objective" hint="Say what should be true at the end. The agent plans, does the work, and has the result checked."><textarea rows={5} autoFocus value={f.objective} onChange={(e) => set({ ...f, objective: e.target.value })} /></Field>
    <div className="grid3">
      <Field label="Agent"><select value={f.role} onChange={(e) => set({ ...f, role: e.target.value })}>{(roles ?? [{ name: "general" }]).filter((r) => !["chat", "verifier"].includes(r.name)).map((r) => <option key={r.name}>{r.name}</option>)}</select></Field>
      <Field label="Model"><select value={f.model} onChange={(e) => set({ ...f, model: e.target.value })}><option value="">Automatic</option>{models?.models.filter((m: Row) => m.capabilities.includes("tools")).map((m: Row) => <option key={m.ref}>{m.ref}</option>)}</select></Field>
      <Field label="Priority"><select value={f.priority} onChange={(e) => set({ ...f, priority: +e.target.value })}><option value={2}>High</option><option value={5}>Normal</option><option value={8}>Low</option></select></Field>
      {!!projects?.length && <Field label="Project"><select value={f.project} onChange={(e) => set({ ...f, project: e.target.value })}><option value="">None</option>{projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></Field>}
    </div>
    <div className="row end"><button className="primary" disabled={!f.objective.trim()}>Start task</button></div>
  </form></Dialog>;
}

function Board() {
  const { data, error } = useApi<Row[]>("tasks?limit=100", ["task.state"], 30);
  if (!data) return <Loading error={error} />;
  return <div className="board">{BOARD.map(([title, fits]) => { const rows = data.filter(fits); return <div key={title}><h3>{title} <span className="hint">{rows.length}</span></h3>
    {rows.slice(0, 12).map((t) => <a className="card" key={t.id} href={`#/tasks/${t.id}`}><span className="clamp">{t.title}</span><span className="hint">{t.state === "waiting" ? <State state={t.state} reason={t.wait_reason} /> : ago(t.updated)}</span></a>)}</div>; })}</div>;
}

function Queue() {
  const { data, error, reload } = useApi<Row[]>("queue", ["task.state"], 15);
  const { run } = useActions();
  if (!data) return <Loading error={error} />;
  const act = (id: string, action: string, body = {}) => run(async () => { await api(`tasks/${id}/${action}`, "POST", body); reload(); });
  return data.length ? <div className="scroll"><table><thead><tr><th>Task</th><th>State</th><th>Continues</th><th>Priority</th><th /></tr></thead><tbody>{data.map((t) => <tr key={t.id}>
    <td><a href={`#/tasks/${t.id}`}>{t.title}</a>{t.creator !== "owner" && <div className="hint">from a server member</div>}</td><td><State state={t.state} reason={t.wait_reason} /></td>
    <td>{t.state !== "waiting" ? "" : t.reset_at ? `when the limit resets, ${ago(t.reset_at)}` : t.wake_at ? `next check ${ago(t.wake_at)}` : "when you act"}</td>
    <td><select aria-label="Priority" value={t.priority <= 3 ? 2 : t.priority >= 7 ? 8 : 5} onChange={(e) => act(t.id, "prioritize", { priority: +e.target.value })}><option value={2}>High</option><option value={5}>Normal</option><option value={8}>Low</option></select></td>
    <td><div className="row nowrap">{t.state === "waiting" ? t.wait_reason !== "question" && <button onClick={() => act(t.id, "resume")}>Resume now</button> : <button onClick={() => act(t.id, "pause")}>Pause</button>}</div></td></tr>)}</tbody></table></div>
    : <Empty>The queue is empty. When a usage limit is reached, unfinished work waits here and continues by itself.</Empty>;
}

export function Tasks() {
  const [view, setView] = useState<"list" | "board" | "queue">("list");
  const [state, setState] = useState("");
  const [size, setSize] = useState(50);
  const [adding, setAdding] = useState(false);
  const { data, error } = useApi<Row[]>(`tasks?state=${state}&limit=${size}`, ["task.state"], 30);
  return <Page title="Tasks" actions={<button className="primary" onClick={() => setAdding(true)}>New task</button>}>
    <div className="filters"><Tabs label="View" value={view} options={[["list", "List"], ["board", "Board"], ["queue", "Queue"]]} onChange={setView} /></div>
    {view === "board" ? <Board /> : view === "queue" ? <Queue /> : <>
    <Tabs label="Filter by state" value={state} options={Object.entries(FILTERS)} onChange={setState} />
    {!data ? <Loading error={error} /> : data.length ? <div className="lines">{data.map((t) => <TaskLine key={t.id} t={t} />)}</div> : <Empty>No tasks here.</Empty>}
    {data?.length === size && size < 200 && <button onClick={() => setSize(200)}>Show more</button>}</>}
    {adding && <NewTask onClose={() => setAdding(false)} />}
  </Page>;
}

const describe = (e: Row): string => {
  const d = JSON.parse(e.data);
  switch (e.type) {
    case "state": return `${d.state}${d.wait_reason ? `: ${d.wait_reason.replace("_", " ")}` : ""}${d.error ? `. ${d.error}` : ""}`;
    case "agent_run": return `${d.role} ran on ${d.model} (${d.reason})`;
    case "verification": return d.achieved ? "Check passed" : `Check found gaps: ${(d.gaps ?? []).join("; ")}`;
    case "plan": return `Planned ${d.steps?.length ?? 0} steps`;
    case "resumed": return `Continued from the last checkpoint (${d.provider})`;
    case "learning": return "Looked at what can be learned from this";
    case "learned": return d.skill ? `${d.decision === "new" ? "Wrote the skill" : "Improved the skill"} ${d.skill}: ${d.reason}` : `Nothing to keep as a skill${d.reason ? `: ${d.reason}` : ""}`;
    case "answer": return `You answered: ${d.text}`;
    default: return e.type.replaceAll("_", " ");
  }
};

export function TaskDetail({ id }: { id: string }) {
  const { data: t, error, reload } = useApi(`tasks/${id}`, ["task.", "tool.end"], 20);
  const { run } = useActions();
  const [answer, setAnswer] = useState("");
  if (!t) return <Page title="Task"><Loading error={error} /></Page>;
  const act = (action: string, body = {}) => run(async () => { await api(`tasks/${id}/${action}`, "POST", body); reload(); });
  const open = !["completed", "failed", "cancelled"].includes(t.state), root = !t.parent_id, paused = t.state === "waiting" && t.wait_reason !== "question";
  const v = t.verification;
  return <Page title={t.title} actions={<>
    {root && open && t.wait_reason !== "paused" && <button onClick={() => act("pause")}>Pause</button>}
    {root && paused && <button className="primary" onClick={() => act("resume")}>Resume now</button>}
    {root && ["failed", "cancelled"].includes(t.state) && <button className="primary" onClick={() => act("resume")}>Try again</button>}
    {open && <button className="danger" onClick={() => act("cancel")}>Cancel task</button>}</>}>
    <p className="meta"><a href={t.parent_id ? `#/tasks/${t.parent_id}` : "#/tasks"}>{t.parent_id ? "Parent task" : "All tasks"}</a><State state={t.state} reason={t.wait_reason} />
      <span>{t.role}</span><span>{t.model_used || "model not chosen yet"}</span><span title={when(t.created)}>started {ago(t.created)}</span>{t.active_s > 1 && <span>{span(t.active_s)} of work</span>}</p>
    {t.wait_reason === "question" && t.state === "waiting" && <form className="callout" onSubmit={(e) => { e.preventDefault(); act("answer", { answer }); }}>
      <Text>{t.question}</Text><Field label="Your answer"><textarea rows={3} value={answer} onChange={(e) => setAnswer(e.target.value)} /></Field><button className="primary" disabled={!answer.trim()}>Send answer</button></form>}
    {t.error && t.state !== "completed" && <Problem>{t.error}{t.wake_at && t.state === "waiting" ? ` Next attempt ${ago(t.wake_at)}.` : ""}</Problem>}
    <div className="split">
      <div>
        {t.result && <Section title="Result"><Text>{t.result}</Text>{t.artifacts.length > 0 && <div className="chips">{t.artifacts.map((a: Row) => <Attachment key={a.id} a={a} />)}</div>}</Section>}
        <Section title="Objective"><Text>{t.objective}</Text></Section>
      </div>
      <div>
        {t.plan.steps?.length > 0 && <Section title="Plan"><ol className="plan">{t.plan.steps.map((s: Row, i: number) => <li key={i} className={s.status}>{s.title}<span className="hint"> {s.status.replace("_", " ")}</span></li>)}</ol></Section>}
        {v.achieved !== undefined && <Section title="Independent check"><Status ok={v.achieved}>{v.achieved ? "Objective met" : "Gaps found"}</Status>
          <ul className="tight">{[...(v.gaps ?? []), ...(v.evidence ?? [])].map((x: string, i: number) => <li key={i}>{x}</li>)}</ul>{v.note && <p className="hint">{v.note}</p>}</Section>}
        {t.children.length > 0 && <Section title="Subagents"><div className="lines">{t.children.map((c: Row) => <a className="line" key={c.id} href={`#/tasks/${c.id}`}><State state={c.state} /><span className="grow clip">{c.role}: {c.title}</span><span className="hint wide">{c.model_used}</span></a>)}</div></Section>}
      </div>
    </div>
    <Section title="Commands and tools">{t.tool_calls.length ? <div className="lines">{t.tool_calls.map((c: Row) => <details key={c.id}><summary className="line"><Status ok={!!c.ok}>{c.tool}</Status><code className="grow clip">{c.args}</code><span className="hint">{(c.duration_ms / 1000).toFixed(1)} s</span></summary><pre>{c.args}</pre><pre>{c.output}</pre></details>)}</div> : <Empty>No tools were used yet.</Empty>}</Section>
    <Section title="History"><ul className="history">{t.events.map((e: Row) => <li key={e.id}><time>{when(e.created)}</time><span>{describe(e)}</span></li>)}</ul></Section>
  </Page>;
}
