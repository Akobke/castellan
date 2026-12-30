import { useEffect, useRef, useState, type ReactNode } from "react";
import { ago, api, bytes, useApi, when, type Row } from "../api";
import { Empty, Loading, Problem, Status, useActions } from "../ui";

/** Light highlighting for YAML and Markdown. The text itself stays a plain textarea on top. */
function paint(text: string, yaml: boolean): ReactNode[] {
  return text.split("\n").map((line, i) => {
    let parts: ReactNode = line;
    if (yaml) {
      const m = /^(\s*(?:- )?)([\w.-]+)(:)(\s.*|)$/.exec(line), comment = /^\s*#/.test(line);
      parts = comment ? <i>{line}</i> : m ? <>{m[1]}<b>{m[2]}</b>{m[3]}{value(m[4])}</> : line;
    } else if (/^#{1,6} /.test(line)) parts = <b>{line}</b>;
    else if (/^\s*(<!--|>)/.test(line)) parts = <i>{line}</i>;
    return <span key={i}>{parts}{"\n"}</span>;
  });
}
const value = (rest: string) => { const at = rest.search(/\s#/); return at < 0 ? <em>{rest}</em> : <><em>{rest.slice(0, at)}</em><i>{rest.slice(at)}</i></>; };

function Editor({ text, yaml, onChange }: { text: string; yaml: boolean; onChange: (t: string) => void }) {
  const back = useRef<HTMLPreElement>(null);
  return <div className="editor"><pre ref={back} aria-hidden>{paint(text, yaml)}</pre>
    <textarea aria-label="File content" spellCheck={!yaml} value={text} onChange={(e) => onChange(e.target.value)}
      onScroll={(e) => { back.current!.scrollTop = e.currentTarget.scrollTop; back.current!.scrollLeft = e.currentTarget.scrollLeft; }} /></div>;
}

/** Line differences from `a` to `b`. */
function compare(a: string, b: string): [string, string][] {
  const x = a.split("\n"), y = b.split("\n"), t = Array.from({ length: x.length + 1 }, () => new Uint32Array(y.length + 1));
  for (let i = x.length - 1; i >= 0; i--) for (let j = y.length - 1; j >= 0; j--) t[i][j] = x[i] === y[j] ? t[i + 1][j + 1] + 1 : Math.max(t[i + 1][j], t[i][j + 1]);
  const out: [string, string][] = [];
  let i = 0, j = 0;
  while (i < x.length || j < y.length) {
    if (i < x.length && j < y.length && x[i] === y[j]) { out.push([" ", x[i]]); i++; j++; }
    else if (j < y.length && (i === x.length || t[i][j + 1] >= t[i + 1][j])) out.push(["+", y[j++]]);
    else out.push(["-", x[i++]]);
  }
  return out.filter((_, k) => out.slice(Math.max(0, k - 2), k + 3).some(([s]) => s !== " "));
}

function File({ name, onSaved }: { name: string; onSaved: () => void }) {
  const { data, error, reload } = useApi(`config/file?name=${encodeURIComponent(name)}`);
  const { run, ask } = useActions();
  const [draft, setDraft] = useState<string>(), [problems, setProblems] = useState<string[]>([]), [old, setOld] = useState<{ title: string; id: string; text: string }>();
  const text = draft ?? data?.text ?? "", dirty = draft !== undefined && draft !== data?.text;
  useEffect(() => {
    if (!dirty) return setProblems([]);
    const t = setTimeout(() => api("config/check", "POST", { name, text }).then((r) => setProblems(r.problems.map((p: Row) => p.message))).catch(() => undefined), 400);
    return () => clearTimeout(t);
  }, [text, dirty, name]);
  if (!data) return <Loading error={error} />;
  const done = () => { setDraft(undefined); setOld(undefined); reload(); onSaved(); };
  const agent = /^agents\/(.+)\.yaml$/.exec(name)?.[1];
  const restore = async (id: string, what: string) => { if (await ask(`The file goes back to ${what}. The current text stays in the version list.`, "Restore")) run(async () => { await api("config/restore", "POST", { name, id }); done(); }, "Restored and in use"); };
  return <div>
    <p className="meta"><span>{data.modified ? `Changed ${ago(data.modified)}` : "Not on disk yet"}</span><span>{data.customized ? data.bundled ? "customized" : "your own file" : "as delivered"}</span></p>
    {data.problems.length > 0 && !dirty && <Problem>{data.problems.join("\n")}</Problem>}
    <Editor text={text} yaml={name.endsWith(".yaml")} onChange={setDraft} />
    {dirty && (problems.length ? <Problem>{problems.join("\n")}</Problem> : <p className="checked"><Status ok>Valid</Status></p>)}
    <div className="row end">{agent && !data.bundled && <button className="danger" onClick={async () => { if (await ask(`The agent ${agent} and its file are removed.`, "Delete agent")) run(async () => { await api(`config/agents/${agent}`, "DELETE"); onSaved(); location.hash = "#/settings/files"; }); }}>Delete agent</button>}
      <button disabled={!dirty} onClick={() => setDraft(undefined)}>Discard changes</button>
      <button className="primary" disabled={!dirty || problems.length > 0} onClick={() => run(async () => { await api("config/file", "PUT", { name, text, modified: data.modified }); done(); }, "Saved and in use")}>Save file</button></div>
    <h3>Versions</h3>
    {data.versions.length || data.customized ? <div className="lines">
      {data.bundled && data.customized && <div className="line"><span className="grow">As delivered</span><button onClick={() => setOld({ title: "the delivered file", id: "", text: data.default })}>Compare</button><button onClick={() => restore("", "how it was delivered")}>Restore</button></div>}
      {data.versions.slice(0, 20).map((v: Row) => <div className="line" key={v.id}><span className="grow">{when(v.created)} <span className="hint">by {v.actor}</span></span><span className="hint">{bytes(v.size)}</span>
        <button onClick={() => run(async () => { setOld({ title: when(v.created), id: v.id, text: (await api(`config/version?name=${encodeURIComponent(name)}&id=${encodeURIComponent(v.id)}`)).text }); })}>Compare</button><button onClick={() => restore(v.id, `the version of ${when(v.created)}`)}>Restore</button></div>)}</div> : <Empty>Each change is kept here.</Empty>}
    {old && <><h3>From {old.title} to the text above</h3><pre className="diff">{compare(old.text, text).map(([s, l], i) => <span key={i} className={s === "+" ? "add" : s === "-" ? "del" : ""}>{s} {l}{"\n"}</span>)}{old.text === text && "No differences"}</pre></>}
  </div>;
}

export function Files({ open }: { open?: string }) {
  const { data, error, reload } = useApi("config", ["settings"]);
  const { run } = useActions();
  const picker = useRef<HTMLInputElement>(null);
  if (!data) return <Loading error={error} />;
  const groups = new Map<string, Row[]>();
  for (const f of data.files) { const g = f.name.split("/")[0]; groups.set(g, [...(groups.get(g) ?? []), f]); }
  const load = (file: File_) => run(async () => { const form = new FormData(); form.append("file", file); const r = await api("config/import", "POST", form); reload(); return r.changed.length ? "Imported and in use" : "Nothing in it was different"; });
  return <><p className="hint">These files are in <code>{data.folder}</code>. You can also edit them there: changes are checked and used within seconds.</p>
    <div className="row filebar"><button onClick={() => run(async () => { const r = await api("config/reload", "POST"); reload(); return r.changed.length ? "Changes loaded" : "Nothing changed"; })}>Reload from disk</button><a className="button" href="/api/config/export" download>Export all</a>
      <button onClick={() => picker.current?.click()}>Import</button><input type="file" hidden ref={picker} accept=".gz,.tgz" onChange={(e) => { if (e.target.files?.[0]) load(e.target.files[0]); e.target.value = ""; }} /></div>
    <div className="files"><div className="tree" role="navigation" aria-label="Configuration files">{[...groups].map(([g, files]) => <div key={g}><h3>{g}</h3>{files.map((f) => <a key={f.name} href={`#/settings/files/${encodeURIComponent(f.name)}`} aria-current={f.name === open ? "page" : undefined}>
      {f.name.split("/").slice(1).join("/")}{f.problems.length > 0 ? <span className="warnish"> has a mistake</span> : f.customized && <span className="hint"> edited</span>}</a>)}</div>)}</div>
      {open ? <File key={open} name={open} onSaved={reload} /> : <Empty>Choose a file. The personality, the instructions and each agent are text files here. Secrets never are.</Empty>}</div></>;
}
type File_ = globalThis.File;
