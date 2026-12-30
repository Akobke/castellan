import { useState } from "react";
import { ago, api, useApi, when, type Row } from "../api";
import { Dialog, Empty, Field, Loading, Page, Tabs, Text, useActions } from "../ui";

function Detail({ skill, onClose }: { skill: Row; onClose: () => void }) {
  const { data } = useApi(`skills/${skill.name}`);
  const { run, ask } = useActions();
  const [file, setFile] = useState("SKILL.md");
  const act = async (action: string, body = {}, done = "Done") => { if (await run(() => api(`skills/${skill.name}/${action}`, "POST", body), done)) onClose(); };
  return <Dialog title={skill.name} onClose={onClose}>
    {data && <><Tabs label="Files" value={file} options={Object.keys(data.files).map((f) => [f, f])} onChange={setFile} />
      <div className="viewer">{file === "SKILL.md" ? <Text>{data.files[file].replace(/^---\n[\s\S]*?\n---\n/, "")}</Text> : <pre>{data.files[file]}</pre>}</div></>}
    <h3>Versions</h3>
    <ul className="history">{skill.versions.map((v: Row) => <li key={v.version}><time>v{v.version}, {when(v.created)}</time><span>{v.note}</span>{v.version !== skill.version && <button onClick={() => act("rollback", { version: v.version }, `Restored v${v.version}`)}>Restore</button>}</li>)}</ul>
    <div className="row end"><button className="danger" onClick={async () => { if (await ask(`${skill.name} and all its versions will be deleted.${skill.origin === "builtin" ? " It is bundled, so it returns at the next start; turn it off instead to keep it away." : ""}`, "Delete skill") && await run(() => api(`skills/${skill.name}`, "DELETE"))) onClose(); }}>Delete</button>
      {skill.origin === "installed" && <button onClick={() => act("update", {}, "Skill updated")}>Update from source</button>}
      <button className="primary" onClick={() => act(skill.enabled ? "disable" : "enable")}>{skill.enabled ? "Turn off" : "Turn on"}</button></div>
  </Dialog>;
}

export function Skills() {
  const { data, error, reload } = useApi<Row[]>("skills", ["skills"]);
  const { run } = useActions();
  const [open, setOpen] = useState<Row>(), [adding, setAdding] = useState(false), [source, setSource] = useState("");
  return <Page title="Skills" actions={<button className="primary" onClick={() => setAdding(true)}>Install skill</button>}>
    {!data ? <Loading error={error} /> : data.length ? <div className="scroll"><table><thead><tr><th>Skill</th><th>Origin</th><th>Used</th><th>State</th><th /></tr></thead><tbody>{data.map((s) =>
      <tr key={s.name} className={s.enabled ? "" : "off"}><td><strong>{s.name}</strong> <span className="hint">v{s.version}</span><div className="hint clamp">{s.description}</div></td><td>{{ builtin: "bundled", agent: "written by the agent", installed: "installed" }[s.origin as "agent"]}</td><td>{s.uses ? `${s.uses} times, ${ago(s.last_used)}` : "not yet"}</td><td>{s.enabled ? "on" : "off"}</td><td><button onClick={() => setOpen(s)}>Open</button></td></tr>)}</tbody></table></div> : <Empty>No skills are installed.</Empty>}
    {open && <Detail skill={open} onClose={() => { setOpen(undefined); reload(); }} />}
    {adding && <Dialog title="Install skill" onClose={() => setAdding(false)}><form onSubmit={async (e) => { e.preventDefault(); if (await run(() => api("skills/install", "POST", { source }), "Installed. Read it, then turn it on.")) { setAdding(false); reload(); } }}>
      <Field label="Git address or folder on the host" hint="The skill starts turned off. Its scripts run with the agent's full access to this machine, so read them before you turn it on."><input autoFocus value={source} onChange={(e) => setSource(e.target.value)} /></Field>
      <div className="row end"><button className="primary" disabled={!source.trim()}>Install skill</button></div></form></Dialog>}
  </Page>;
}
