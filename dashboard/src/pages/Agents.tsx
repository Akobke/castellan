import { useState } from "react";
import { ago, api, useApi, type Row } from "../api";
import { Dialog, Empty, Field, Loading, Page, Section, State, useActions } from "../ui";

function EditRole({ role, groups, models, onClose }: { role: Row; groups: string[]; models: Row[]; onClose: () => void }) {
  const { run } = useActions();
  const [f, set] = useState({ model: role.model ?? "", instructions: role.instructions, tools: role.tools as string[] });
  const save = async (body: Row) => { if (await run(() => api(`roles/${role.name}`, "PUT", body), "Role saved")) onClose(); };
  return <Dialog title={`Edit ${role.name}`} onClose={onClose}>
    <Field label="Model"><select value={f.model} onChange={(e) => set({ ...f, model: e.target.value })}><option value="">Automatic, by routing policy</option>{models.filter((m) => m.capabilities.includes("tools")).map((m) => <option key={m.ref}>{m.ref}</option>)}</select></Field>
    <Field label="Instructions"><textarea rows={6} value={f.instructions} onChange={(e) => set({ ...f, instructions: e.target.value })} /></Field>
    <fieldset><legend>Tools</legend><div className="checks">{groups.map((g) => <label key={g}><input type="checkbox" checked={f.tools.includes(g)} onChange={(e) => set({ ...f, tools: e.target.checked ? [...f.tools, g] : f.tools.filter((x) => x !== g) })} />{g}</label>)}</div></fieldset>
    <div className="row end">{role.custom && <button onClick={() => save({})}>Restore defaults</button>}<button className="primary" onClick={() => save(f)}>Save role</button></div>
  </Dialog>;
}

export function Agents() {
  const { data, error, reload } = useApi("agents", ["task.state", "tool.start"], 15);
  const models = useApi("models").data?.models ?? [];
  const [edit, setEdit] = useState<Row>();
  if (!data) return <Page title="Agents"><Loading error={error} /></Page>;
  return <Page title="Agents">
    <Section title={data.running.length ? "Running now" : "No agents are running"} aside={`${data.slots_used} of ${data.limits.max_concurrent_agents} slots in use`}>
      {data.running.length ? <div className="lines">{data.running.map((a: Row) => <a className="line" key={a.id} href={`#/tasks/${a.id}`} style={{ paddingLeft: `${12 + a.depth * 26}px` }}>
        <State state={a.state} /><strong>{a.role}</strong><span className="grow clip">{a.last_action ? <code>{a.last_action.tool} {a.last_action.args}</code> : a.title}</span><span className="hint wide">{a.model_used}</span></a>)}</div>
        : <Empty>Agents appear here as a tree while they work: a task at the top and the specialists it delegated to below it.</Empty>}
    </Section>
    <Section title="Roles"><div className="scroll"><table><thead><tr><th>Role</th><th>Purpose</th><th>Model</th><th>Tools</th><th /></tr></thead><tbody>{data.roles.map((r: Row) =>
      <tr key={r.name}><td><strong>{r.name}</strong>{r.custom && <span className="hint"> edited</span>}</td><td>{r.description}</td><td>{r.model || "automatic"}</td><td className="hint">{r.tools.join(", ")}</td><td><button onClick={() => setEdit(r)}>Edit</button></td></tr>)}</tbody></table></div></Section>
    {data.recent.length > 0 && <Section title="Recent subagents"><div className="lines">{data.recent.map((a: Row) => <a className="line" key={a.id} href={`#/tasks/${a.id}`}><State state={a.state} /><strong>{a.role}</strong><span className="grow clip">{a.title}</span><span className="hint wide">{a.model_used}</span><span className="hint">{ago(a.created)}</span></a>)}</div></Section>}
    {edit && <EditRole role={edit} groups={data.groups} models={models} onClose={() => { setEdit(undefined); reload(); }} />}
  </Page>;
}
