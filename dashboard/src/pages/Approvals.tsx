import { ago, api, type Row } from "../api";
import { Text, useActions } from "../ui";

/** Requests that wait for the owner. */
export function Approvals({ items, onChange }: { items: Row[]; onChange: () => void }) {
  const { run } = useActions();
  const decide = (a: Row, answer: string) => run(async () => { const r = await api(`approvals/${a.id}/${answer}`, "POST"); onChange(); return r.message; });
  return <>{items.map((a) => <div className="callout" key={a.id}><strong>{a.title}</strong><Text>{a.detail}</Text>
    <p className="hint">Asked {ago(a.created)} by {a.requested_by}{a.task_id && <> for <a href={`#/tasks/${a.task_id}`}>this task</a></>}</p>
    <div className="row"><button className="primary" onClick={() => decide(a, "approve")}>Approve</button><button onClick={() => decide(a, "decline")}>Decline</button></div></div>)}</>;
}
