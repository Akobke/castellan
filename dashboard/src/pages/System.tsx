import { useState } from "react";
import { ago, api, bytes, span, useApi, when, type Row } from "../api";
import { Dialog, Empty, Loading, Meter, Page, Section, Status, useActions } from "../ui";

export function System() {
  const { data, error } = useApi("system", ["heartbeat"], 10);
  const backups = useApi<Row[]>("backups"), browser = useApi("browser", ["tool.end"]), settings = useApi("settings", ["settings"]), mcp = useApi("mcp", ["mcp", "settings"]);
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
        <div className="lines">{Object.entries(data.components).map(([n, ok]) => <div className="line" key={n}><Status ok={!!ok}>{n}</Status>{data.platforms.filter((p: Row) => p.name === n).map((p: Row) => <span className="hint grow" key={n}>{p.state}</span>)}</div>)}</div>
        <dl className="facts"><dt>Running for</dt><dd>{span(data.uptime)}</dd><dt>Host up for</dt><dd>{span(data.host_uptime)}</dd><dt>Memory used by the agent</dt><dd>{bytes(data.process_memory)}</dd><dt>Child processes</dt><dd>{data.children}</dd><dt>Database</dt><dd>{bytes(data.database_bytes)}</dd></dl>
      </Section>
    </div>
    {(proposal || update?.previous) && <Section title="Self-update">
      {proposal && <div className="callout"><strong>The agent proposes a change to its own code</strong><p>{proposal.summary}</p><pre>{proposal.stat}</pre><p className="hint">Its tests pass. Applying it restarts the agent. If the new version does not start, the old one comes back by itself.</p>
        <div className="row"><button className="primary" onClick={() => run(() => api("self-update/apply", "POST"), "Installed, restarting")}>Apply and restart</button><button onClick={() => run(async () => { await api("self-update/reject", "POST"); settings.reload(); })}>Discard</button></div></div>}
      {update?.previous && <p>Earlier version: <code>{update.previous.slice(0, 10)}</code> <button onClick={async () => { if (await ask("The agent goes back to the version before the last self-update and restarts.", "Go back")) run(() => api("self-update/rollback", "POST"), "Restarting on the earlier version"); }}>Go back to it</button></p>}
    </Section>}
    <Section title="Outside MCP servers" aside={<a href={`#/settings/files/${encodeURIComponent("tools/mcp.yaml")}`}>Edit as file</a>}>{mcp.data && (mcp.data.servers.length ? <>
      <div className="lines">{mcp.data.servers.map((s: Row) => { const offered = s.tools.filter((t: Row) => t.offered_as); return <details key={s.name}><summary className="line"><Status ok={s.state === "ready"} off={s.state === "off" || s.state === "connecting"}>{{ ready: "connected", off: "off", connecting: "connecting" }[s.state as "ready"] ?? "not connected"}</Status><strong>{s.name}</strong><span className="grow clip hint">{s.error || s.target}</span><span className="hint">{offered.length} of {s.tools.length} tools offered</span></summary>
        {s.tools.length ? <ul className="history">{s.tools.map((t: Row) => <li key={t.name}><time>{t.offered_as ? "offered" : "left out"}</time><span><code>{t.name}</code> <span className="hint">{t.why_not ? `${t.why_not}. ` : ""}{t.description}</span></span></li>)}</ul> : <p className="hint">No tools are known yet.</p>}</details>; })}</div>
      {mcp.data.agents_without.length > 0 && <p className="problem">Not used by {mcp.data.agents_without.join(", ")}: add mcp to the line tools: [...] in their files.</p>}</> : <Empty>None. Add one in tools/mcp.yaml to give agents the tools of another program or service.</Empty>)}</Section>
    <Section title="Browser">{browser.data && (browser.data.available ? <>
      {browser.data.sessions.length ? <div className="lines">{browser.data.sessions.map((s: Row) => <div className="line" key={s.name}><strong>{s.name}</strong><span className="grow clip hint">{s.tabs[s.active_tab]?.url}</span><button onClick={() => run(async () => setShot((await api(`browser/${s.name}/screenshot`)).image))}>View</button></div>)}</div> : <Empty>No browser sessions are open.</Empty>}
      {browser.data.activity.length > 0 && <ul className="history">{browser.data.activity.slice(0, 10).map((a: Row, i: number) => <li key={i}><time>{ago(a.ts)}</time><span>{a.action} <span className="hint">{a.url}</span></span></li>)}</ul>}</> : <Empty>{browser.data.detail}</Empty>)}</Section>
    <Section title="Backups" aside={<button onClick={() => run(async () => { await api("backups", "POST"); backups.reload(); }, "Backup written")}>Back up now</button>}>
      {backups.data?.length ? <div className="scroll"><table><tbody>{backups.data.map((b) => <tr key={b.name}><td>{b.name}</td><td>{when(b.created)}</td><td className="r">{bytes(b.size)}</td><td className="r"><a href={`/api/backups/${b.name}`} download>Download</a></td></tr>)}</tbody></table></div> : <Empty>A backup is written every night. Credentials are left out.</Empty>}</Section>
    {shot && <Dialog title="Browser" onClose={() => setShot(undefined)}><img className="shot" src={`data:image/jpeg;base64,${shot}`} alt="Current browser page" /></Dialog>}
  </Page>;
}
