import { useEffect, useState } from "react";
import { ago, api, useApi, when, type Row } from "../api";
import { Dialog, Empty, Field, Loading, Page, Section, Status, useActions } from "../ui";

const SPEC: Record<string, [string, string]> = { cron: ["0 7 * * 1-5", "Minute, hour, day, month, weekday"], interval: ["30m", "Like 30m, 2h or 1d"], delay: ["45m", "Runs once, this long from now"], once: ["2027-01-15T09:00", "Date and time, runs once"] };

function NewJob({ onClose }: { onClose: () => void }) {
  const { run } = useActions();
  const [f, set] = useState<Row>({ name: "", kind: "cron", spec: "", action: "task", payload: "", condition: "", notify: "always" });
  const on = (key: string) => (e: { target: { value: string } }) => set({ ...f, [key]: e.target.value });
  return <Dialog title="New job" onClose={onClose}><form onSubmit={async (e) => { e.preventDefault(); if (await run(() => api("jobs", "POST", f), "Job created")) onClose(); }}>
    <Field label="Name"><input value={f.name} onChange={on("name")} autoFocus /></Field>
    <div className="grid3">
      <Field label="When"><select value={f.kind} onChange={on("kind")}><option value="cron">Cron schedule</option><option value="interval">Every…</option><option value="delay">After…</option><option value="once">At a time</option></select></Field>
      <Field label="Schedule" hint={SPEC[f.kind][1]}><input value={f.spec} placeholder={SPEC[f.kind][0]} onChange={on("spec")} /></Field>
      <Field label="Report"><select value={f.notify} onChange={on("notify")}><option value="always">Every run</option><option value="change">When the result changes</option><option value="failure">Only failures</option><option value="never">Never</option></select></Field>
    </div>
    <Field label="Do"><select value={f.action} onChange={on("action")}><option value="task">Give an agent a task</option><option value="shell">Run a command, without a model</option><option value="notify">Send a reminder</option></select></Field>
    <Field label={{ task: "Objective", shell: "Command", notify: "Message" }[f.action as "task"]}><textarea rows={4} value={f.payload} onChange={on("payload")} /></Field>
    <Field label="Condition (optional)" hint="A command. The job only runs when it exits with 0."><input value={f.condition} onChange={on("condition")} /></Field>
    <div className="row end"><button className="primary" disabled={!f.payload.trim() || !f.spec.trim()}>Create job</button></div>
  </form></Dialog>;
}

export function Schedule() {
  const { data, error, reload } = useApi<Row[]>("jobs", ["task.state", "notification"], 20);
  const file = useApi("heartbeat/file");
  const { run, ask } = useActions();
  const [adding, setAdding] = useState(false);
  const [text, setText] = useState<string>();
  useEffect(() => { if (file.data && text === undefined) setText(file.data.text); }, [file.data, text]);
  const act = (id: string, action: string, done?: string) => run(async () => { await api(`jobs/${id}/${action}`, "POST"); reload(); }, done);
  return <Page title="Schedule" actions={<button className="primary" onClick={() => setAdding(true)}>New job</button>}>
    <Section title="Jobs">{!data ? <Loading error={error} /> : data.length ? <div className="scroll"><table><thead><tr><th>Job</th><th>Schedule</th><th>Next run</th><th>Last run</th><th /></tr></thead><tbody>{data.map((j) =>
      <tr key={j.id} className={j.enabled ? "" : "off"}><td><strong>{j.name}</strong><div className="hint clamp">{j.action}: {j.payload}</div></td><td><code>{j.spec}</code></td><td title={when(j.next_run)}>{j.enabled ? ago(j.next_run) : "off"}</td>
        <td>{j.last_run ? <Status ok={!/fail|error/.test(j.last_status)}>{j.last_status}, {ago(j.last_run)}</Status> : j.last_status || "not yet"}</td>
        <td><div className="row nowrap"><button onClick={() => act(j.id, "run", "Started")}>Run now</button><button onClick={() => act(j.id, j.enabled ? "disable" : "enable")}>{j.enabled ? "Turn off" : "Turn on"}</button>
          <button className="danger" onClick={async () => { if (await ask(`"${j.name}" will be removed.`, "Delete job")) run(async () => { await api(`jobs/${j.id}`, "DELETE"); reload(); }); }}>Delete</button></div></td></tr>)}</tbody></table></div>
      : <Empty>No jobs yet. You can also ask for one in chat, for example "check my backups every morning at seven".</Empty>}</Section>
    <Section title="Standing instructions" aside={<button onClick={() => run(() => api("heartbeat", "POST"), "Heartbeat finished")}>Run heartbeat now</button>}>
      <p className="hint prose">The heartbeat checks the host every few minutes without using a model. When you write instructions here, it also wakes the agent now and then to follow them. How often is limited in Settings.</p>
      <textarea className="mono" rows={9} aria-label="Standing instructions" value={text ?? ""} onChange={(e) => setText(e.target.value)} />
      <div className="row end"><button className="primary" disabled={text === file.data?.text} onClick={() => run(async () => { await api("heartbeat/file", "PUT", { text }); file.reload(); }, "Instructions saved")}>Save instructions</button></div>
    </Section>
    {adding && <NewJob onClose={() => { setAdding(false); reload(); }} />}
  </Page>;
}
