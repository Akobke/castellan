import { Paperclip, SendHorizontal, Square, X } from "lucide-react";
import { Fragment, useEffect, useRef, useState } from "react";
import { api, useApi, useEvents, when, type Row } from "../api";
import { Page, Text, useActions } from "../ui";

export function Chat() {
  const { data, reload } = useApi("chat", ["chat.done", "chat.file"]);
  const { run, ask } = useActions();
  const [text, setText] = useState("");
  const [files, setFiles] = useState<Row[]>([]);
  const [stream, setStream] = useState("");
  const [tool, setTool] = useState("");
  const [sent, setSent] = useState<string>();
  const fresh = useRef(false), bottom = useRef<HTMLDivElement>(null), picker = useRef<HTMLInputElement>(null);
  const busy: string | null = sent ?? data?.busy ?? null;

  useEvents((e) => {
    if (busy && e.task_id === busy) {
      if (e.type === "chat.delta") { const reset = fresh.current; fresh.current = false; setTool(""); setStream((s) => (reset ? "" : s) + e.text); }
      if (e.type === "chat.message") fresh.current = true;
      if (e.type === "tool.start") setTool(e.tool);
    }
    if (e.type === "chat.done" && e.conversation_id === data?.conversation_id && e.task_id === busy) { setSent(undefined); setStream(""); setTool(""); reload(); }
  });
  useEffect(() => { bottom.current?.scrollIntoView({ block: "end" }); }, [data?.messages?.length, stream, tool]);

  const upload = (list: FileList | File[]) => run(async () => {
    for (const file of list) { const form = new FormData(); form.append("file", file); const f = await api("uploads", "POST", form); setFiles((x) => [...x, f]); }
  });
  const send = () => run(async () => {
    const { task_id } = await api("chat", "POST", { text, attachments: files.map((f) => f.id) });
    fresh.current = false; setSent(task_id); setText(""); setFiles([]); setStream(""); reload();
  });
  const ready = text.trim() || files.length;
  return <Page title="Chat" actions={<button onClick={async () => { if (await ask("The agent starts fresh and no longer sees the earlier messages. The conversation record and long-term memory stay.", "Start over")) run(async () => { await api("chat", "DELETE"); reload(); }); }}>Start over</button>}>
    <div className="chat" onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); upload(e.dataTransfer.files); }}>
      <div className="messages">
        {data && !data.messages.length && <p className="empty">Ask a question, or describe work to be done. Long work moves to a background task and reports back here.</p>}
        {data?.messages.map((m: Row) => <Fragment key={m.id}><article className={m.role}>
          <Text>{m.content}</Text>
          {m.attachments.map((a: Row) => <Attachment key={a.id} a={a} />)}
          <footer title={when(m.created)}>{[m.model, when(m.created)].filter(Boolean).join(" · ")}</footer></article>
          {m.problem && <p className="unanswered">{m.problem}</p>}</Fragment>)}
        {busy && <article className="assistant live">{stream && <Text>{stream}</Text>}<footer>{tool ? `Using ${tool}…` : stream ? "Writing…" : "Working…"}</footer></article>}
        <div ref={bottom} />
      </div>
      <form className="composer" onSubmit={(e) => { e.preventDefault(); if (ready) send(); }}>
        {files.length > 0 && <div className="chips">{files.map((f) => <span key={f.id} className="chip">{f.name}<button type="button" aria-label={`Remove ${f.name}`} onClick={() => setFiles(files.filter((x) => x !== f))}><X size={13} /></button></span>)}</div>}
        <div className="row">
          <button type="button" className="icon" aria-label="Attach files" onClick={() => picker.current?.click()}><Paperclip size={18} /></button>
          <input type="file" multiple hidden ref={picker} onChange={(e) => { if (e.target.files) upload(e.target.files); e.target.value = ""; }} />
          <textarea aria-label="Message" rows={Math.min(8, text.split("\n").length)} placeholder="Message" value={text} onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); if (ready) send(); } }}
            onPaste={(e) => { if (e.clipboardData.files.length) { e.preventDefault(); upload(e.clipboardData.files); } }} />
          {busy && !ready ? <button type="button" className="icon" aria-label="Stop" onClick={() => run(() => api(`tasks/${busy}/cancel`, "POST"))}><Square size={16} /></button>
            : <button className="primary icon" aria-label="Send" disabled={!ready}><SendHorizontal size={18} /></button>}
        </div>
      </form>
    </div>
  </Page>;
}

export function Attachment({ a }: { a: Row }) {
  const url = `/api/artifacts/${a.id}`;
  return /\.(png|jpe?g|gif|webp)$/i.test(a.name) ? <a href={url} target="_blank" rel="noreferrer"><img src={url} alt={a.name} /></a> : <a className="chip" href={url}>{a.name}</a>;
}
