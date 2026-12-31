import { useState } from "react";
import { ago, api, useApi, type Row } from "../api";
import { Dialog, Empty, Field, Loading, Page, Problem, Status, Tabs, useActions } from "../ui";

const RIGHTS: Row = {
  look: ["Look only", "An account there that cannot become root. It can still change files that this account may write."],
  ask: ["Ask first", "Every command waits until you approve it. You see the exact command."],
  full: ["Full", "Commands run at once, as root where the account may do that."],
};

function Settings({ server, agents, onSaved }: { server?: Row; agents: string[]; onSaved: (name: string) => void }) {
  const { run } = useActions();
  const [f, setF] = useState<Row>(server ?? { name: "", address: "", port: 22, user: "castellan", rights: "look", agents: ["*"], note: "", enabled: true });
  const set = (key: string, value: unknown) => setF({ ...f, [key]: value });
  const all = f.agents.includes("*");
  return <form onSubmit={async (e) => { e.preventDefault();
    const { address, port, user, rights, note, enabled } = f;
    if (await run(() => api(`servers/${f.name}`, "PUT", { create: !server, values: { address: address.trim(), port: Number(port), user: user.trim(), rights, note: note.trim(), enabled, agents: f.agents } }), "Saved")) onSaved(f.name); }}>
    {!server && <Field label="Name" hint="Lowercase letters, digits and hyphens, for example web or backup-2."><input autoFocus value={f.name} onChange={(e) => set("name", e.target.value.toLowerCase())} /></Field>}
    <Field label="Address" hint={server && "After a change of the address or the port, you confirm the identity again."}><input value={f.address} placeholder="192.168.1.20 or web.example.org" onChange={(e) => set("address", e.target.value)} /></Field>
    <Field label="SSH port"><input type="number" min={1} max={65535} value={f.port} onChange={(e) => set("port", e.target.value)} /></Field>
    <Field label="Rights" hint={RIGHTS[f.rights][1]}><select value={f.rights} onChange={(e) => set("rights", e.target.value)}>{Object.entries(RIGHTS).map(([k, v]) => <option key={k} value={k}>{(v as string[])[0]}</option>)}</select></Field>
    <Field label="Account there" hint="The setup command creates it if it does not exist. For look only it must not have sudo."><input value={f.user} onChange={(e) => set("user", e.target.value)} /></Field>
    <fieldset className="field"><legend>Agents that may use it</legend>
      <label className="check"><input type="checkbox" checked={all} onChange={(e) => set("agents", e.target.checked ? ["*"] : [])} /> All with access to the shell</label>
      {!all && <div className="checks">{agents.map((a) => <label key={a}><input type="checkbox" checked={f.agents.includes(a)} onChange={(e) => set("agents", e.target.checked ? [...f.agents, a] : f.agents.filter((x: string) => x !== a))} /> {a}</label>)}</div>}
    </fieldset>
    <Field label="What it is for" hint="The agents read this."><input value={f.note} maxLength={300} onChange={(e) => set("note", e.target.value)} /></Field>
    <label className="check"><input type="checkbox" checked={f.enabled} onChange={(e) => set("enabled", e.target.checked)} /> Turned on</label>
    <div className="row end"><button className="primary" disabled={!f.name || !f.address.trim() || !f.user.trim()}>Save</button></div>
  </form>;
}

function Connect({ server, reload }: { server: Row; reload: () => void }) {
  const { run, ask } = useActions();
  const [found, setFound] = useState<Row>(), [key, setKey] = useState(""), [own, setOwn] = useState(false), [busy, setBusy] = useState("");
  const act = async (action: string, body = {}, done?: string) => {
    setBusy(action);
    let answer: Row = {};
    const ok = await run(async () => { answer = await api(`servers/${server.name}/${action}`, "POST", body); }, done);
    setBusy(""); reload();
    return ok ? answer : undefined;
  };
  const copy = () => run(() => navigator.clipboard ? navigator.clipboard.writeText(server.setup) : Promise.reject(new Error("The browser allows copying only on localhost or over https. Select the text instead.")), "Copied");
  return <>
    <Problem>{server.problem}</Problem>
    <h3>1. Allow the key</h3>
    <p>Run this on {server.address}, signed in with an account that may use sudo, or as root. It creates the account {server.user} if there is none, and lets this key in.</p>
    <pre className="setup">{server.setup}</pre>
    <div className="row end"><button onClick={() => setOwn(!own)}>Use a key of my own</button>
      <button onClick={async () => { if (await ask(`A new key is made for ${server.name}. The current one stops working until you run the setup command there again.`, "Make a new key")) act("new-key", {}, "New key made"); }}>New key</button>
      <button className="primary" onClick={copy}>Copy</button></div>
    {own && <form onSubmit={async (e) => { e.preventDefault(); if (await act("key", { text: key }, "Key stored")) { setKey(""); setOwn(false); } }}>
      <Field label="Private key" hint="Without a passphrase. It is stored in a file that only Castellan's account can read, and never shown again. If it already works there, skip the command above."><textarea rows={5} value={key} autoComplete="off" spellCheck={false} onChange={(e) => setKey(e.target.value)} /></Field>
      <div className="row end"><button className="primary" disabled={!key.trim()}>Store key</button></div></form>}
    <h3>2. Confirm its identity</h3>
    {server.fingerprint && !found && <p>Confirmed: <code>{server.fingerprint}</code></p>}
    {found && <><p>{server.address} shows this {found.type}{found.same ? ", the one you confirmed" : found.known ? ", which is not the one you confirmed" : ""}:</p><pre>{found.fingerprint}</pre>
      {!found.same && <p>Compare it with what this prints on the server: <code>for f in /etc/ssh/ssh_host_*.pub; do ssh-keygen -lf $f; done</code></p>}</>}
    <div className="row end"><button disabled={!!busy} onClick={async () => setFound(await act("scan"))}>{busy === "scan" ? "Asking…" : server.fingerprint ? "Look again" : "Ask for its identity"}</button>
      {found && !found.same && <button className="primary" onClick={async () => { if (await act("trust", { host_key: found.host_key }, "Identity confirmed")) setFound(undefined); }}>It is the same, confirm</button>}</div>
    <h3>3. Test</h3>
    <p><Health server={server} /></p>
    <div className="row end"><button className="primary" disabled={!server.host_key || !!busy} onClick={() => act("test")}>{busy === "test" ? "Connecting…" : "Test connection"}</button></div>
  </>;
}

function Health({ server: s }: { server: Row }) {
  if (!s.enabled) return <Status ok={false} off>off</Status>;
  if (!s.host_key) return <Status ok={false}>identity not confirmed</Status>;
  if (!s.state.checked) return <Status ok={false} off>not tested</Status>;
  return <><Status ok={s.state.ok}>{s.state.ok ? `worked ${ago(s.state.checked)}${s.state.root ? ", may become root" : ""}` : "problem"}</Status>{s.state.error && <span className="hint block">{s.state.error}</span>}</>;
}

function Detail({ server, agents, onClose, reload }: { server: Row; agents: string[]; onClose: () => void; reload: () => void }) {
  const { run, ask } = useActions();
  const [tab, setTab] = useState<"connect" | "settings">("connect");
  return <Dialog title={server.name} onClose={onClose}>
    <Tabs label="Server" value={tab} options={[["connect", "Connection"], ["settings", "Settings"]]} onChange={setTab} />
    {tab === "connect" ? <Connect server={server} reload={reload} /> : <>
      <Settings server={server} agents={agents} onSaved={() => { reload(); setTab("connect"); }} />
      <h3>Remove</h3><p>Castellan forgets the server and deletes its key here. The account on the server stays.</p>
      <div className="row end"><button className="danger" onClick={async () => { if (await ask(`${server.name} and its key are deleted here. The account ${server.user} on ${server.address} stays until you remove it there.`, "Remove server") && await run(() => api(`servers/${server.name}`, "DELETE"), "Removed")) onClose(); }}>Remove server</button></div></>}
  </Dialog>;
}

export function Servers() {
  const { data, error, reload } = useApi("servers", ["settings"]);
  const [open, setOpen] = useState(""), [adding, setAdding] = useState(false);
  const server = data?.servers.find((s: Row) => s.name === open);
  return <Page title="Servers" actions={<button className="primary" onClick={() => setAdding(true)}>Add server</button>}>
    {!data ? <Loading error={error} /> : <>
      <p>Other machines that Castellan looks after over SSH, each with its own key and rights.</p>
      {data.servers.length ? <div className="scroll"><table><thead><tr><th>Server</th><th>Rights</th><th>Agents</th><th>Connection</th><th /></tr></thead><tbody>{data.servers.map((s: Row) =>
        <tr key={s.name} className={s.enabled ? "" : "off"}><td><strong>{s.name}</strong> <code>{s.user}@{s.address}{s.port !== 22 && `:${s.port}`}</code><div className="hint clamp">{s.note}</div></td><td>{RIGHTS[s.rights][0]}</td>
          <td>{s.agents.includes("*") ? "all" : s.agents.join(", ") || "none"}</td><td><Health server={s} /></td><td><button onClick={() => setOpen(s.name)}>Open</button></td></tr>)}</tbody></table></div>
        : <Empty>None yet. Add one, run one command there, and confirm its identity.</Empty>}
      <p className="hint">"Look only" is a firm boundary, because the other server enforces it. "Ask first" is a rule Castellan keeps: an agent with full access to this machine could read the keys here and get around it. Where that matters, use an account that may do only what it should.</p></>}
    {adding && data && <Dialog title="Add server" onClose={() => setAdding(false)}><Settings agents={data.agents} onSaved={(name) => { setAdding(false); reload(); setOpen(name); }} /></Dialog>}
    {data && server && <Detail key={server.name} server={server} agents={data.agents} onClose={() => { setOpen(""); reload(); }} reload={reload} />}
  </Page>;
}
