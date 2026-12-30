import { useState } from "react";
import { ago, api, useApi, useRoute, type Row } from "../api";
import { Field, Loading, Page, Problem, Section, Status, Tabs, useActions } from "../ui";
import { Files } from "./Files";

const TITLES: Record<string, string> = {
  "agent/preferences.yaml": "Agent", "security/access-control.yaml": "Access", "security/policies.yaml": "Approvals and locks", "providers/providers.yaml": "Providers", "providers/routing.yaml": "Routing",
  "discord/discord.yaml": "Discord", "telegram/telegram.yaml": "Telegram", "discord/workspace.yaml": "Discord server layout", "discord/notifications.yaml": "Notifications and digest", "tools/tools.yaml": "Tools and browser", "tools/mcp.yaml": "Outside MCP servers", "memory/memory.yaml": "Memory and conversations",
  "tasks/tasks.yaml": "Tasks and queue", "tasks/scheduling.yaml": "Heartbeat and schedule", "system/system.yaml": "Dashboard and retention",
};
const SECRETS: [string, string, string?][] = [["DISCORD_TOKEN", "Discord bot token"], ["TELEGRAM_TOKEN", "Telegram bot token", "Then run castellan telegram-pair on the machine."], ["OPENROUTER_API_KEY", "OpenRouter key"], ["ANTHROPIC_API_KEY", "Anthropic API key", "Storing it changes nothing by itself. API billing also needs your confirmation under Models."], ["DASHBOARD_PASSWORD", "Dashboard password", "At least 10 characters. Signs out every other session."]];
const words = (path: string) => { const w = path.split(".")[1].replaceAll("_", " ").replace(/\b(id|ids|usd|url|mb|dm)\b/g, (x) => x === "ids" ? "IDs" : x === "usd" ? "($)" : x.toUpperCase()).replace(/ s$/, " (seconds)").replace(/ MS$| ms$/, " (milliseconds)"); return w; };

function Setting({ s, save }: { s: Row; save: (path: string, v: unknown) => Promise<boolean> }) {
  const list = Array.isArray(s.value) && s.value.every((x: unknown) => typeof x !== "object"), complex = typeof s.value === "object" && !list;
  const show = () => list ? s.value.join(", ") : complex ? JSON.stringify(s.value, null, 2) : String(s.value);
  const [draft, setDraft] = useState<string>(), [bad, setBad] = useState("");
  const section = s.path.split(".")[0], label = `${section[0].toUpperCase()}${section.slice(1)}: ${words(s.path)}`;
  const hint = <>{s.help} <span className="origin">{s.overridden ? <>Set in {s.source}{s.modified ? `, changed ${ago(s.modified)}` : ""}. <button type="button" className="link" onClick={(e) => { e.preventDefault(); setDraft(undefined); save(s.path, null); }}>Use the default</button></> : "Default."}{s.restart_pending ? " Restart the agent to apply it." : s.restart ? " Needs a restart." : ""}</span></>;
  if (typeof s.value === "boolean") return <div className="toggle"><span><label htmlFor={s.path}>{label}</label><small>{hint}</small></span><input id={s.path} type="checkbox" role="switch" checked={s.value} onChange={(e) => save(s.path, e.target.checked)} /></div>;
  if (s.choices.length) return <div className="field"><label htmlFor={s.path}>{label}</label><select id={s.path} value={s.value} onChange={(e) => save(s.path, e.target.value)}>{s.choices.map((c: string) => <option key={c} value={c}>{c || "default"}</option>)}</select><small>{hint}</small></div>;
  const commit = async () => {
    if (draft === undefined || draft === show()) return setDraft(undefined);
    let next: unknown = draft;
    try {
      if (list) next = draft.split(/[,\n]+/).map((x) => x.trim()).filter(Boolean);
      else if (complex) next = JSON.parse(draft);
      else if (typeof s.default === "number") { if (draft.trim() === "" || Number.isNaN(Number(draft))) throw new Error("Enter a number"); next = draft.trim().length > 15 ? draft.trim() : Number(draft); }
    } catch (e) { return setBad((e as Error).message); }
    setBad("");
    if (await save(s.path, next)) setDraft(undefined);
  };
  const props = { id: s.path, value: draft ?? show(), onChange: (e: { target: { value: string } }) => setDraft(e.target.value), onBlur: commit };
  return <div className="field"><label htmlFor={s.path}>{label}</label>{complex ? <textarea className="mono" rows={Math.min(14, props.value.split("\n").length + 1)} {...props} />
    : <input {...props} inputMode={typeof s.default === "number" ? "decimal" : undefined} onKeyDown={(e) => { if (e.key === "Enter") commit(); }} />}<small>{hint}</small>{bad && <Problem>{bad}</Problem>}</div>;
}

function Secret({ item: [name, label, hint], set, reload }: { item: (typeof SECRETS)[number]; set: boolean; reload: () => void }) {
  const { run } = useActions();
  const [value, setValue] = useState("");
  return <form onSubmit={async (e) => { e.preventDefault(); if (await run(() => api(`secrets/${name}`, "PUT", { value }), `${label} stored`)) { setValue(""); reload(); } }}>
    <Field label={label} hint={hint}><div className="row nowrap"><input type="password" autoComplete="new-password" placeholder={set ? "Stored. Enter a new one to replace it." : "Not set"} value={value} onChange={(e) => setValue(e.target.value)} /><button disabled={!value}>Store</button></div></Field></form>;
}

/** A secret for an outside MCP server, which the owner names. */
function NewSecret({ reload }: { reload: () => void }) {
  const { run } = useActions();
  const [name, setName] = useState(""), [value, setValue] = useState("");
  return <form onSubmit={async (e) => { e.preventDefault(); if (await run(() => api(`secrets/${name}`, "PUT", { value }), `${name} stored`)) { setName(""); setValue(""); reload(); } }}>
    <Field label="New secret for an MCP server" hint="A name such as MCP_GITHUB. Use it in tools/mcp.yaml as {secret: MCP_GITHUB}."><div className="row nowrap"><input style={{ minWidth: 0 }} aria-label="Name" placeholder="MCP_NAME" value={name} onChange={(e) => setName(e.target.value.toUpperCase())} /><input style={{ minWidth: 0 }} type="password" aria-label="Value" autoComplete="new-password" value={value} onChange={(e) => setValue(e.target.value)} /><button style={{ flexShrink: 0 }} disabled={!value || !/^MCP_[A-Z0-9_]{1,40}$/.test(name)}>Store</button></div></Field></form>;
}

export function Settings() {
  const { data, error, reload } = useApi("settings", ["settings"]);
  const { run } = useActions();
  const route = useRoute(), tab = (route[1] ?? "options") as "options" | "files" | "credentials";
  const [q, setQ] = useState(""), [mine, setMine] = useState(false);
  if (!data) return <Page title="Settings"><Loading error={error} /></Page>;
  const save = (path: string, v: unknown) => run(async () => { await api("settings", "PATCH", { [path]: v }); await reload(); }, v === null ? "Back to the default" : "Saved");
  const rows = data.settings.filter((s: Row) => (!mine || s.overridden) && `${s.path} ${words(s.path)} ${s.help}`.toLowerCase().includes(q.toLowerCase()));
  const waiting = data.settings.filter((s: Row) => s.restart_pending);
  return <Page title="Settings">
    <Tabs label="Part" value={tab} options={[["options", "Options"], ["files", "Files"], ["credentials", "Credentials"]]} onChange={(t) => { location.hash = `#/settings/${t}`; }} />
    {tab === "files" ? <Files open={route[2]} /> : tab === "credentials" ? <div className="settings"><Section title="Credentials" aside={<Status ok>Never in configuration files, backups or logs</Status>}>
      {SECRETS.map((s) => <Secret key={s[0]} item={s} set={data.secrets[s[0] === "DASHBOARD_PASSWORD" ? "DASHBOARD_PASSWORD_HASH" : s[0]]} reload={reload} />)}
      {Object.keys(data.secrets).filter((k) => k.startsWith("MCP_")).map((k) => <Secret key={k} item={[k, k, "Used by an outside MCP server."]} set reload={reload} />)}
      <NewSecret reload={reload} />
      <p className="hint">Claude signs in separately. On the host, run <code>claude auth login</code>. Castellan never reads or stores that login.</p></Section>
      <Section title="Folders"><dl className="facts folders"><dt>Configuration</dt><dd><code>{data.folders.config}</code></dd><dt>Data</dt><dd><code>{data.folders.data}</code></dd><dt>Logs</dt><dd><code>{data.folders.logs}</code></dd></dl></Section></div>
      : <div className="settings"><div className="filters"><input type="search" aria-label="Find a setting" placeholder="Find a setting" value={q} onChange={(e) => setQ(e.target.value)} /><label className="check"><input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} />Only what I changed</label></div>
        {waiting.length > 0 && <p className="problem">Restart the agent under System to apply: {waiting.map((s: Row) => words(s.path)).join(", ")}</p>}
        {Object.entries(TITLES).map(([file, title]) => { const items = rows.filter((s: Row) => s.file === file); return items.length > 0 && <Section key={file} title={title} aside={<a href={`#/settings/files/${encodeURIComponent(file)}`}>Edit as file</a>}>{items.map((s: Row) => <Setting key={s.path} s={s} save={save} />)}</Section>; })}
        {!rows.length && <p className="empty">Nothing matches.</p>}</div>}
  </Page>;
}
