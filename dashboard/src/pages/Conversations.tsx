import { useEffect, useState } from "react";
import { ago, api, useApi, when, type Row } from "../api";
import { Empty, Loading, Page, Section, Tabs, Text, useActions } from "../ui";

const SCOPE: Record<string, string> = { private: "private", project: "shared in its project", server: "shared in the server", public: "public" };

export function ConversationLine({ c }: { c: Row }) {
  return <a className="line memory" href={`#/conversations/${c.id}`}><span className="kind">{c.kind}</span><span className="grow"><strong>{c.title || "Untitled"}</strong><span className="hint clamp">{c.snippet || c.summary || c.objective}</span></span>
    <span className="hint wide">{c.creator === "owner" ? SCOPE[c.visibility] : `a member's, ${SCOPE[c.visibility]}`}</span><span className="hint">{ago(c.updated)}</span></a>;
}

export function Conversations() {
  const [q, setQ] = useState(""), [find, setFind] = useState(""), [status, setStatus] = useState<"active" | "archived">("active");
  useEffect(() => { const t = setTimeout(() => setFind(q), 300); return () => clearTimeout(t); }, [q]);
  const { data, error } = useApi<Row[]>(`conversations?${new URLSearchParams({ q: find, status })}`, ["chat.done"]);
  return <Page title="Conversations">
    <div className="filters"><input type="search" aria-label="Search conversations" placeholder="Search by topic or words" value={q} onChange={(e) => setQ(e.target.value)} />
      {!find && <Tabs label="Status" value={status} options={[["active", "Active"], ["archived", "Archived"]]} onChange={setStatus} />}</div>
    {!data ? <Loading error={error} /> : data.length ? <div className="lines">{data.map((c) => <ConversationLine key={c.id} c={c} />)}</div>
      : <Empty>{find ? "No conversation matches." : "Each direct message, channel and thread gets a record here. It stays when the Discord channel is deleted."}</Empty>}
  </Page>;
}

export function ConversationDetail({ id }: { id: string }) {
  const { data: c, error, reload } = useApi(`conversations/${id}`, ["chat.done"]);
  const { run } = useActions();
  if (!c) return <Page title="Conversation"><Loading error={error} /></Page>;
  const act = (action: string) => run(async () => { const r = await api(`conversations/${id}/${action}`, "POST"); reload(); return r.message; });
  return <Page title={c.title || "Conversation"} actions={<><button onClick={() => act("summarize")}>Update summary</button><button onClick={() => act(c.status === "archived" ? "reopen" : "archive")}>{c.status === "archived" ? "Reopen" : "Archive"}</button>
    <a className="button" href={`/api/conversations/${id}/export`} download>Markdown</a><a className="button" href={`/api/conversations/${id}/export?format=json`} download>JSON</a></>}>
    <p className="meta"><a href="#/conversations">All conversations</a><span>{c.kind}</span><span>{SCOPE[c.visibility]}</span><span>{c.status}</span>{c.project_id && <a href={`#/projects/${c.project_id}`}>Project</a>}{c.url && <a href={c.url} target="_blank" rel="noreferrer">Open in Discord</a>}</p>
    <div className="split"><Section title="Messages">{c.messages.length ? <div className="messages">{c.messages.map((m: Row) => <article key={m.id} className={m.role}><Text>{m.content}</Text><footer>{[m.role === "user" ? m.author_name || "You" : m.model, when(m.created)].filter(Boolean).join(" · ")}</footer></article>)}</div> : <Empty>No messages yet.</Empty>}</Section>
      <Section title="Record"><Text>{c.record.replace(/^# .*\n/, "")}</Text></Section></div>
  </Page>;
}
