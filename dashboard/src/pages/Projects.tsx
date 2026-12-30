import { useState } from "react";
import { ago, api, useApi, type Row } from "../api";
import { Dialog, Empty, Field, Loading, Page, Section, Text, useActions } from "../ui";

function NewProject({ onClose }: { onClose: () => void }) {
  const { run } = useActions();
  const [f, set] = useState({ name: "", purpose: "", shared: false });
  return <Dialog title="New project" onClose={onClose}><form onSubmit={async (e) => { e.preventDefault(); if (await run(() => api("projects", "POST", f), "Project created")) onClose(); }}>
    <Field label="Name"><input autoFocus value={f.name} onChange={(e) => set({ ...f, name: e.target.value })} /></Field>
    <Field label="Purpose"><textarea rows={3} value={f.purpose} onChange={(e) => set({ ...f, purpose: e.target.value })} /></Field>
    <label className="check"><input type="checkbox" checked={f.shared} onChange={(e) => set({ ...f, shared: e.target.checked })} />Members of your Discord server may see it</label>
    <div className="row end"><button className="primary" disabled={!f.name.trim()}>Create project</button></div></form></Dialog>;
}

export function Projects() {
  const { data, error, reload } = useApi<Row[]>("projects", ["task.state"]);
  const [adding, setAdding] = useState(false);
  return <Page title="Projects" actions={<button className="primary" onClick={() => setAdding(true)}>New project</button>}>
    {!data ? <Loading error={error} /> : data.length ? <div className="lines">{data.map((p) => <a className="line memory" key={p.id} href={`#/projects/${p.id}`}><span className="grow"><strong>{p.name}</strong><span className="hint clamp">{p.state || p.purpose}</span></span>
      <span className="hint">{p.open_tasks} open {p.open_tasks === 1 ? "task" : "tasks"}</span><span className="hint wide">{p.visibility}</span><span className="hint wide">{p.status}</span><span className="hint">{ago(p.updated)}</span></a>)}</div>
      : <Empty>A project keeps its purpose, state, decisions, tasks and conversations together. In Discord, ask for one: "Create a channel for the RadioTrack project".</Empty>}
    {adding && <NewProject onClose={() => { setAdding(false); reload(); }} />}
  </Page>;
}

export function ProjectDetail({ id }: { id: string }) {
  const { data: p, error, reload } = useApi(`projects/${id}`, ["task.state"]);
  const { run, ask } = useActions();
  if (!p) return <Page title="Project"><Loading error={error} /></Page>;
  const act = (action: string) => run(async () => { const r = await api(`projects/${id}/${action}`, "POST"); reload(); return r.message; });
  const shared = p.visibility === "shared";
  return <Page title={p.name} actions={<><button onClick={() => act("summarize")}>Update summary</button>
    <button onClick={async () => { if (shared || await ask("Members of your Discord server will be able to see this project's record.", "Share project")) act(shared ? "unshare" : "share"); }}>{shared ? "Make private" : "Share"}</button>
    <button onClick={async () => { if (p.status === "archived") act("reopen"); else if (await ask("Its channel moves to the archive. All records stay, and you can reopen it.", "Archive project")) act("archive"); }}>{p.status === "archived" ? "Reopen" : "Archive"}</button>
    <a className="button" href={`/api/projects/${id}/export`} download>Markdown</a><a className="button" href={`/api/projects/${id}/export?format=json`} download>JSON</a></>}>
    <p className="meta"><a href="#/projects">All projects</a><span>{p.status}</span><span>{p.visibility}</span></p>
    <Section title="Record"><Text>{p.record.replace(/^# .*\n/, "")}</Text></Section>
  </Page>;
}
