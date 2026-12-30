import { useState } from "react";
import { api, useApi, type Row } from "../api";
import { Field, Loading, Page, Section, Status, useActions } from "../ui";

type Item = [path: string, label: string, hint?: string];
const GROUPS: [string, Item[]][] = [
  ["Agent", [["agent.name", "Name"], ["agent.instructions", "Instructions for every agent", "Added to each prompt, for example how to address you."], ["agent.workspace", "Working folder", "Empty means the workspace folder in Castellan's home."]]],
  ["How work is done", [["orchestration.plan", "Plan before starting"], ["orchestration.verify", "Have results checked by a second agent", "Costs about one extra run per task."],
    ["limits.max_concurrent_tasks", "Tasks at the same time"], ["limits.max_concurrent_agents", "Agents at the same time"], ["limits.max_delegation_depth", "Levels of delegation"], ["limits.max_subagents_per_task", "Subagents per task"],
    ["limits.max_revisions", "Corrections after a failed check"], ["limits.max_attempts", "Attempts after an error"], ["limits.task_timeout_s", "Longest working time per task, in seconds"], ["limits.min_free_memory_mb", "Hold new tasks below this much free memory, in MB"]]],
  ["Claude", [["claude.enabled", "Use Claude", "Through the Claude Code CLI, signed in with your own plan. An API key is never used."], ["claude.allow_usage_credits", "Allow usage credits", "Off: when the plan's limit is reached, work waits for the reset. On: Claude may continue on pay-as-you-go credits, if you turned them on in your Claude account."],
    ["claude.effort", "Effort", "Empty for the default, or low, medium, high."], ["claude.stop_at_utilization", "Stop at this share of the usage limit", "0.97 keeps a little back for your own use."]]],
  ["Ollama", [["ollama.enabled", "Use Ollama"], ["ollama.url", "Address"], ["ollama.num_ctx", "Context size"], ["ollama.embedding_model", "Embedding model", "Empty picks one that is installed."], ["ollama.preferred", "Preferred model per kind of work"]]],
  ["OpenRouter", [["openrouter.enabled", "Use OpenRouter", "Off by default. Paid models also need to be allowed below."], ["openrouter.allowed_models", "Paid models that may be used", "Patterns such as google/*. Free models are always allowed."], ["openrouter.blocked_models", "Models that are never used"],
    ["openrouter.daily_limit_usd", "Daily limit, in dollars"], ["openrouter.monthly_limit_usd", "Monthly limit, in dollars"], ["openrouter.preferred", "Preferred model per kind of work"]]],
  ["Routing", [["routing.fallback", "Try the next model when one fails"], ["routing.tasks_wait_for_primary", "Tasks wait for the first choice", "When Claude's limit is reached, tasks wait instead of moving to a weaker model. Chat always moves on."], ["routing.learned", "Learn from results", "Reorders models by how often they succeeded, once there is enough history."], ["routing.policies", "Policies"]]],
  ["Memory", [["memory.enabled", "Use long-term memory"], ["memory.retrieve_limit", "Memories per prompt"], ["memory.archive_after_days", "Archive unused, unimportant memories after this many days"], ["memory.workflow_repeat_threshold", "Repeats before a workflow becomes a skill"]]],
  ["Heartbeat and schedule", [["heartbeat.enabled", "Heartbeat"], ["heartbeat.interval_s", "Seconds between checks", "These do not use a model."], ["heartbeat.wake_interval_s", "Seconds between wake-ups for standing instructions"], ["heartbeat.max_wakes_per_day", "Wake-ups per day at most"], ["heartbeat.disk_alert_percent", "Warn when the disk is this full, in percent"], ["heartbeat.backup_keep", "Backups to keep"], ["scheduler.timezone", "Time zone for jobs", "Empty uses the host's, or a name such as Europe/Berlin."]]],
  ["Discord", [["discord.enabled", "Use Discord"], ["discord.owner_ids", "Your Discord user ID", "Only these accounts get an answer. In Discord: Settings, Advanced, Developer Mode; then right-click your name and copy the ID."], ["discord.channel_ids", "Channels where no mention is needed"], ["discord.notify_channel_id", "Channel for notifications", "0 sends them to you as a direct message."], ["discord.guild_id", "Server ID", "Makes new slash commands appear at once in that server."]]],
  ["Dashboard, browser and updates", [["dashboard.host", "Listen on", "127.0.0.1 is this machine only. Use 0.0.0.0 for your network. Needs a restart."], ["dashboard.port", "Port"], ["dashboard.allowed_hosts", "Extra host names", "Needed when you reach the dashboard under a name, for example behind a reverse proxy."], ["browser.enabled", "Browser"], ["browser.headless", "Hide the browser window"], ["self_update.enabled", "Let the agent propose changes to its own code"], ["self_update.require_approval", "Ask me before a self-update is installed"]]],
];
const SECRETS: Item[] = [["DISCORD_TOKEN", "Discord bot token"], ["OPENROUTER_API_KEY", "OpenRouter key"], ["DASHBOARD_PASSWORD", "Dashboard password", "At least 10 characters. Signs out every other session."]];
const at = (o: Row, path: string) => path.split(".").reduce((x, k) => x?.[k], o);

function Setting({ item: [path, label, hint], value, save }: { item: Item; value: unknown; save: (path: string, v: unknown) => Promise<boolean> }) {
  const complex = typeof value === "object", list = Array.isArray(value), long = path === "agent.instructions";
  const show = () => list ? (value as unknown[]).join(", ") : complex ? JSON.stringify(value, null, 2) : String(value);
  const [draft, setDraft] = useState<string>();
  const [bad, setBad] = useState("");
  if (typeof value === "boolean") return <label className="toggle"><span><span>{label}</span>{hint && <small>{hint}</small>}</span><input type="checkbox" role="switch" checked={value} onChange={(e) => save(path, e.target.checked)} /></label>;
  const commit = async () => {
    if (draft === undefined || draft === show()) return setDraft(undefined);
    let next: unknown = draft;
    try {
      if (list) next = draft.split(/[,\s]+/).filter(Boolean).map((x) => /^\d{1,15}$/.test(x) ? Number(x) : x);
      else if (complex) next = JSON.parse(draft);
      else if (typeof value === "number") { next = Number(draft); if (draft.trim() === "" || Number.isNaN(next)) throw new Error("Enter a number"); }
    } catch (e) { return setBad((e as Error).message); }
    setBad("");
    if (await save(path, next)) setDraft(undefined);
  };
  const props = { value: draft ?? show(), onChange: (e: { target: { value: string } }) => setDraft(e.target.value), onBlur: commit };
  return <Field label={label} hint={bad || hint}>{complex && !list || long ? <textarea className={long ? "" : "mono"} rows={long ? 3 : Math.min(14, props.value.split("\n").length + 1)} {...props} />
    : <input {...props} inputMode={typeof value === "number" ? "decimal" : undefined} onKeyDown={(e) => { if (e.key === "Enter") commit(); }} />}</Field>;
}

function Secret({ item: [name, label, hint], set, reload }: { item: Item; set: boolean; reload: () => void }) {
  const { run } = useActions();
  const [value, setValue] = useState("");
  return <form onSubmit={async (e) => { e.preventDefault(); if (await run(() => api(`secrets/${name}`, "PUT", { value }), `${label} stored`)) { setValue(""); reload(); } }}>
    <Field label={label} hint={hint}><div className="row nowrap"><input type="password" autoComplete="new-password" placeholder={set ? "Stored. Enter a new one to replace it." : "Not set"} value={value} onChange={(e) => setValue(e.target.value)} /><button disabled={!value}>Store</button></div></Field></form>;
}

export function Settings() {
  const { data, error, reload } = useApi("settings", ["settings"]);
  const { run } = useActions();
  if (!data) return <Page title="Settings"><Loading error={error} /></Page>;
  const save = (path: string, v: unknown) => run(async () => { await api("settings", "PATCH", { [path]: v }); await reload(); }, "Saved");
  return <Page title="Settings"><div className="settings">
    <Section title="Credentials" aside={<Status ok>Stored only in {data.home}/.env</Status>}>{SECRETS.map((s) => <Secret key={s[0]} item={s} set={data.secrets[s[0] === "DASHBOARD_PASSWORD" ? "DASHBOARD_PASSWORD_HASH" : s[0]]} reload={reload} />)}
      <p className="hint">Claude signs in separately. On the host, run <code>claude auth login</code>. Castellan never reads or stores that login.</p></Section>
    {GROUPS.map(([title, items]) => <Section key={title} title={title}>{items.map((item) => <Setting key={item[0]} item={item} value={at(data.values, item[0])} save={save} />)}</Section>)}
  </div></Page>;
}
