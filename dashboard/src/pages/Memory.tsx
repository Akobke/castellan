import { useEffect, useState } from "react";
import { ago, api, useApi, when, type Row } from "../api";
import { Dialog, Empty, Field, Loading, Page, Tabs, useActions } from "../ui";

const KINDS = ["preference", "fact", "decision", "outcome", "workflow", "episode", "lesson"];
const TRUST: Record<string, string> = { owner: "from you", agent: "learned by the agent", external: "from outside content" };

function Edit({ item, onClose }: { item: Row; onClose: () => void }) {
  const { run, ask } = useActions();
  const [f, set] = useState({ content: item.content ?? "", kind: item.kind ?? "fact", importance: item.importance ?? 0.6 });
  const save = async (body: Row) => { if (await run(() => item.id ? api(`memories/${item.id}`, "PATCH", body) : api("memories", "POST", body), "Memory saved")) onClose(); };
  return <Dialog title={item.id ? "Edit memory" : "New memory"} onClose={onClose}>
    <Field label="Memory"><textarea rows={5} autoFocus value={f.content} onChange={(e) => set({ ...f, content: e.target.value })} /></Field>
    <div className="grid3"><Field label="Kind"><select value={f.kind} onChange={(e) => set({ ...f, kind: e.target.value })}>{KINDS.map((k) => <option key={k}>{k}</option>)}</select></Field>
      <Field label={`Importance: ${Math.round(f.importance * 100)}%`}><input type="range" min={0} max={1} step={0.05} value={f.importance} onChange={(e) => set({ ...f, importance: +e.target.value })} /></Field></div>
    {item.id && <p className="hint">{TRUST[item.trust]}. Created {when(item.created)}{item.source_type && ` by ${item.source_type} ${item.source_id}`}. Used {item.access_count} times.</p>}
    <div className="row end">{item.id && <><button className="danger" onClick={async () => { if (await ask("This memory will be deleted for good. Archiving keeps it out of the way instead.", "Delete memory") && await run(() => api(`memories/${item.id}`, "DELETE"))) onClose(); }}>Delete</button>
      <button onClick={() => save({ status: item.status === "active" ? "archived" : "active" })}>{item.status === "active" ? "Archive" : "Restore"}</button></>}
      <button className="primary" disabled={!f.content.trim()} onClick={() => save(f)}>Save memory</button></div>
  </Dialog>;
}

export function Memory() {
  const [q, setQ] = useState(""), [find, setFind] = useState("");
  const [kind, setKind] = useState(""), [status, setStatus] = useState<"active" | "archived">("active"), [semantic, setSemantic] = useState(false);
  const [offset, setOffset] = useState(0), [edit, setEdit] = useState<Row>();
  useEffect(() => { const t = setTimeout(() => { setFind(q); setOffset(0); }, 250); return () => clearTimeout(t); }, [q]);
  const { data, error, reload } = useApi(`memories?${new URLSearchParams({ q: find, kind, status, semantic: String(semantic), limit: "50", offset: String(offset) })}`, ["memory"]);
  const { run } = useActions();
  return <Page title="Memory" actions={<><a className="button" href="/api/memories/export" download>Export</a><button onClick={() => run(async () => { await api("memories/consolidate", "POST"); reload(); }, "Memory tidied")}>Tidy now</button><button className="primary" onClick={() => setEdit({})}>New memory</button></>}>
    <div className="filters"><input type="search" aria-label="Search memory" placeholder="Search" value={q} onChange={(e) => setQ(e.target.value)} />
      <select aria-label="Kind" value={kind} onChange={(e) => { setKind(e.target.value); setOffset(0); }}><option value="">Every kind</option>{KINDS.map((k) => <option key={k}>{k}</option>)}</select>
      <Tabs label="Status" value={status} options={[["active", "Active"], ["archived", "Archived"]]} onChange={(v) => { setStatus(v); setOffset(0); }} />
      <label className="check"><input type="checkbox" checked={semantic} onChange={(e) => setSemantic(e.target.checked)} />Search by meaning, as the agent does</label></div>
    {!data ? <Loading error={error} /> : data.items.length ? <><p className="hint">{data.total} {data.total === 1 ? "memory" : "memories"}</p><div className="lines">{data.items.map((m: Row) =>
      <button className="line memory" key={m.id} onClick={() => setEdit(m)}><span className="kind">{m.kind}</span><span className="grow clamp">{m.content}</span><span className={m.trust === "external" ? "hint warnish" : "hint wide"}>{TRUST[m.trust]}</span><span className="hint">{m.score ? `${Math.round(m.score * 100)}% match` : ago(m.updated)}</span></button>)}</div>
      {data.total > 50 && !semantic && <div className="row"><button disabled={!offset} onClick={() => setOffset(offset - 50)}>Newer</button><span className="hint">{offset + 1} to {Math.min(offset + 50, data.total)}</span><button disabled={offset + 50 >= data.total} onClick={() => setOffset(offset + 50)}>Older</button></div>}</>
      : <Empty>{find || kind ? "Nothing matches." : "The agent stores preferences, facts, decisions and the outcome of its tasks here. You can add your own."}</Empty>}
    {edit && <Edit item={edit} onClose={() => { setEdit(undefined); reload(); }} />}
  </Page>;
}
