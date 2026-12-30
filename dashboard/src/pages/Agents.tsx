import { useState } from "react";
import { ago, api, useApi, type Row } from "../api";
import { Dialog, Empty, Field, Loading, Page, Section, State, useActions } from "../ui";

const TEMPLATE = (name: string) => `description: What ${name} is for. Other agents read this when they delegate.
category: ""        # reasoning, coding, research, infrastructure ... or empty
model: ""           # <provider>/<model>, or empty to follow the routing policies
tools: [web, memory, conversations, skill]
instructions: |
  Write what this agent should do and how.
`;

function NewAgent({ onClose }: { onClose: () => void }) {
  const { run } = useActions();
  const [name, setName] = useState("");
  return <Dialog title="New agent" onClose={onClose}><form onSubmit={async (e) => { e.preventDefault();
    if (await run(() => api("config/file", "PUT", { name: `agents/${name}.yaml`, text: TEMPLATE(name) }), "Agent created")) location.hash = `#/settings/files/${encodeURIComponent(`agents/${name}.yaml`)}`; }}>
    <Field label="Name" hint="Lowercase letters, digits and hyphens. This creates a file that you edit next."><input autoFocus value={name} onChange={(e) => setName(e.target.value.toLowerCase())} /></Field>
    <div className="row end"><button className="primary" disabled={!/^[a-z][a-z0-9-]+$/.test(name)}>Create agent</button></div></form></Dialog>;
}

export function Agents() {
  const { data, error, reload } = useApi("agents", ["task.state", "tool.start"], 15);
  const [adding, setAdding] = useState(false);
  if (!data) return <Page title="Agents"><Loading error={error} /></Page>;
  return <Page title="Agents" actions={<button className="primary" onClick={() => setAdding(true)}>New agent</button>}>
    <Section title={data.running.length ? "Running now" : "No agents are running"} aside={`${data.slots_used} of ${data.limits.max_concurrent_agents} slots in use`}>
      {data.running.length ? <div className="lines">{data.running.map((a: Row) => <a className="line" key={a.id} href={`#/tasks/${a.id}`} style={{ paddingLeft: `${12 + a.depth * 26}px` }}>
        <State state={a.state} /><strong>{a.role}</strong><span className="grow clip">{a.last_action ? <code>{a.last_action.tool} {a.last_action.args}</code> : a.title}</span><span className="hint wide">{a.model_used}</span></a>)}</div>
        : <Empty>Agents appear here as a tree while they work: a task at the top and the specialists it delegated to below it.</Empty>}
    </Section>
    <Section title="Defined agents"><div className="scroll"><table><thead><tr><th>Agent</th><th>Purpose</th><th>Model</th><th>Tools</th><th /></tr></thead><tbody>{data.roles.map((r: Row) =>
      <tr key={r.name}><td><strong>{r.name}</strong>{r.custom && <span className="hint"> edited</span>}</td><td>{r.description}</td><td>{r.model || "automatic"}</td><td className="hint">{r.tools.join(", ")}</td><td><a className="button" href={`#/settings/files/${encodeURIComponent(r.file)}`}>Edit</a></td></tr>)}</tbody></table></div></Section>
    {data.recent.length > 0 && <Section title="Recent subagents"><div className="lines">{data.recent.map((a: Row) => <a className="line" key={a.id} href={`#/tasks/${a.id}`}><State state={a.state} /><strong>{a.role}</strong><span className="grow clip">{a.title}</span><span className="hint wide">{a.model_used}</span><span className="hint">{ago(a.created)}</span></a>)}</div></Section>}
    {adding && <NewAgent onClose={() => { setAdding(false); reload(); }} />}
  </Page>;
}
