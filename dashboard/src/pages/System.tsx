import { useState } from "react";
import { ago, api, bytes, span, useApi, when, type Row } from "../api";
import { Dialog, Empty, Loading, Meter, Page, Section, Status, useActions } from "../ui";

export function System() {
  const { data, error } = useApi("system", ["heartbeat"], 10);
  const backups = useApi<Row[]>("backups"), browser = useApi("browser", ["tool.end"]), settings = useApi("settings", ["settings"]);
  const { run, ask } = useActions();
  const [shot, setShot] = useState<string>();
  if (!data) return <Page title="System"><Loading error={error} /></Page>;
  const update = settings.data?.self_update, proposal = update?.proposal;
  return <Page title="System" actions={<button onClick={async () => { if (await ask("Running tasks stop now and continue after the restart.", "Restart agent")) run(() => api("restart", "POST"), "Restarting"); }}>Restart agent</button>}>
    <div className="split">
      <Section title="Host">
        <Meter label="Processor" percent={data.cpu} detail={`${data.cores} cores, load ${data.load.toFixed(2)}`} />
        <Meter label="Memory" percent={data.memory} detail={`${bytes(data.memory_used)} of ${bytes(data.memory_total)}`} />
        <Meter label="Disk" percent={data.disk} detail={`${bytes(data.disk_used)} of ${bytes(data.disk_total)}`} />
      </Section>
      <Section title="Agent">
        <div className="lines">{Object.entries(data.components).map(([n, ok]) => <div className="line" key={n}><Status ok={!!ok}>{n}</Status>{n === "discord" && <span className="hint grow">{data.discord}</span>}</div>)}</div>
        <dl className="facts"><dt>Running for</dt><dd>{span(data.uptime)}</dd><dt>Host up for</dt><dd>{span(data.host_uptime)}</dd><dt>Memory used by the agent</dt><dd>{bytes(data.process_memory)}</dd><dt>Child processes</dt><dd>{data.children}</dd><dt>Database</dt><dd>{bytes(data.database_bytes)}</dd></dl>
      </Section>
    </div>
    {(proposal || update?.previous) && <Section title="Self-update">
      {proposal && <div className="callout"><strong>The agent proposes a change to its own code</strong><p>{proposal.summary}</p><pre>{proposal.stat}</pre><p className="hint">Its tests pass. Applying it restarts the agent. If the new version does not start, the old one comes back by itself.</p>
        <div className="row"><button className="primary" onClick={() => run(() => api("self-update/apply", "POST"), "Installed, restarting")}>Apply and restart</button><button onClick={() => run(async () => { await api("self-update/reject", "POST"); settings.reload(); })}>Discard</button></div></div>}
      {update?.previous && <p>Earlier version: <code>{update.previous.slice(0, 10)}</code> <button onClick={async () => { if (await ask("The agent goes back to the version before the last self-update and restarts.", "Go back")) run(() => api("self-update/rollback", "POST"), "Restarting on the earlier version"); }}>Go back to it</button></p>}
    </Section>}
    <Section title="Browser">{browser.data && (browser.data.available ? <>
      {browser.data.sessions.length ? <div className="lines">{browser.data.sessions.map((s: Row) => <div className="line" key={s.name}><strong>{s.name}</strong><span className="grow clip hint">{s.url}</span><button onClick={() => run(async () => setShot((await api(`browser/${s.name}/screenshot`)).image))}>View</button></div>)}</div> : <Empty>No browser sessions are open.</Empty>}
      {browser.data.activity.length > 0 && <ul className="history">{browser.data.activity.slice(0, 10).map((a: Row, i: number) => <li key={i}><time>{ago(a.at)}</time><span>{a.action} <span className="hint">{a.url}</span></span></li>)}</ul>}</> : <Empty>{browser.data.detail}</Empty>)}</Section>
    <Section title="Backups" aside={<button onClick={() => run(async () => { await api("backups", "POST"); backups.reload(); }, "Backup written")}>Back up now</button>}>
      {backups.data?.length ? <div className="scroll"><table><tbody>{backups.data.map((b) => <tr key={b.name}><td>{b.name}</td><td>{when(b.created)}</td><td className="r">{bytes(b.size)}</td><td className="r"><a href={`/api/backups/${b.name}`} download>Download</a></td></tr>)}</tbody></table></div> : <Empty>A backup is written every night. Credentials are left out.</Empty>}</Section>
    {shot && <Dialog title="Browser" onClose={() => setShot(undefined)}><img className="shot" src={shot.startsWith("data:") ? shot : `data:image/png;base64,${shot}`} alt="Current browser page" /></Dialog>}
  </Page>;
}
