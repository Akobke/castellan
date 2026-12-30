import { useEffect, useState } from "react";
import { useApi, when, type Row } from "../api";
import { Empty, Loading, Page, Status, Tabs } from "../ui";

const KINDS = { agent: "Agent", errors: "Problems", tools: "Commands and tools", providers: "Models", audit: "Audit" };
type Kind = keyof typeof KINDS;

function Entry({ kind, r }: { kind: Kind; r: Row }) {
  const time = r.created ? when(r.created) : new Date(r.ts).toLocaleString([], { dateStyle: "medium", timeStyle: "medium" });
  if (kind === "audit") return <div className="line"><time>{time}</time><span className="kind">{r.actor}</span><strong>{r.action}</strong><code className="grow clip" title={r.detail}>{r.detail}</code></div>;
  if (kind === "tools") return <details><summary className="line"><time>{time}</time><Status ok={!!r.ok}>{r.tool}</Status><code className="grow clip">{r.args}</code></summary><pre>{r.args}</pre><pre>{r.output}</pre></details>;
  if (kind === "providers") return <details><summary className="line"><time>{time}</time><Status ok={!!r.ok}>{r.provider}/{r.model}</Status><span className="grow clip">{r.error || r.reason}</span></summary><pre>{JSON.stringify({ ...r, considered: JSON.parse(r.considered || "[]") }, null, 2)}</pre></details>;
  return <details><summary className="line"><time>{time}</time><span className={`level ${r.level}`}>{r.level}</span><span className="kind">{r.logger}</span><span className="grow clip">{r.msg}</span></summary><pre>{JSON.stringify(r, null, 2)}</pre></details>;
}

export function Logs() {
  const [kind, setKind] = useState<Kind>("agent"), [q, setQ] = useState(""), [find, setFind] = useState(""), [follow, setFollow] = useState(true);
  useEffect(() => { const t = setTimeout(() => setFind(q), 250); return () => clearTimeout(t); }, [q]);
  const { data, error, reload, setData } = useApi<Row[]>(`logs?${new URLSearchParams({ kind, q: find })}`, [], follow ? 5 : 0);
  return <Page title="Logs" actions={<button onClick={reload}>Refresh</button>}>
    <div className="filters"><Tabs label="Log" value={kind} options={Object.entries(KINDS) as [Kind, string][]} onChange={(k) => { setData(undefined); setKind(k); }} />
      <input type="search" aria-label="Search logs" placeholder="Search" value={q} onChange={(e) => setQ(e.target.value)} />
      <label className="check"><input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} />Follow</label></div>
    {!data ? <Loading error={error} /> : data.length ? <div className="lines logs">{data.map((r, i) => <Entry key={r.id ?? `${r.ts}${i}`} kind={kind} r={r} />)}</div> : <Empty>Nothing here{find ? " matches" : ""}.</Empty>}
  </Page>;
}
