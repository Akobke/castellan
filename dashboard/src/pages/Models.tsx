import { useState } from "react";
import { ago, api, count, usd, useApi, when, type Row } from "../api";
import { Empty, Loading, Meter, Page, Section, Status, useActions } from "../ui";

export function Models() {
  const { data, error, reload } = useApi("models", ["settings"], 30);
  const { run } = useActions();
  const [q, setQ] = useState("");
  if (!data) return <Page title="Models"><Loading error={error} /></Page>;
  const select = (ref: string) => run(async () => { await api("models/select", "POST", { ref }); reload(); }, ref === "auto" ? "Automatic selection is on" : `Now using ${ref}`);
  const models = data.models.filter((m: Row) => m.ref.toLowerCase().includes(q.toLowerCase()));
  const or = data.usage.openrouter, limits = Object.entries(data.usage.claude_limits ?? {}) as [string, Row][];
  return <Page title="Models" actions={<><button onClick={() => run(async () => { await api("providers/refresh", "POST"); reload(); }, "Providers checked")}>Check providers</button>{data.override !== "auto" && <button className="primary" onClick={() => select("auto")}>Back to automatic</button>}</>}>
    <div className="split">
      <Section title="Providers"><div className="lines">{data.providers.map((p: Row) => <div className="line top" key={p.name}><Status ok={p.ok} off={p.kind === "disabled"}>{p.name}</Status>
        <span className="grow hint">{p.detail}{p.reset_at ? `, resets ${ago(p.reset_at)}` : ""}</span><span className="hint wide">{{ subscription: "Claude plan", local: "free, local", metered: "pay per use" }[p.billing as "local"]}</span></div>)}</div></Section>
      <Section title="Limits">
        {limits.map(([name, l]) => <Meter key={name} label={`Claude, ${name.replace("_", " ")} window`} percent={(l.utilization ?? 0) * 100} detail={l.resets_at ? `Resets ${ago(l.resets_at)}` : undefined} />)}
        {or?.daily_limit !== undefined && <><Meter label="OpenRouter today" percent={or.daily_limit ? (or.day / or.daily_limit) * 100 : 0} detail={`${usd(or.day)} of ${usd(or.daily_limit)}`} />
          <Meter label="OpenRouter this month" percent={or.monthly_limit ? (or.month / or.monthly_limit) * 100 : 0} detail={`${usd(or.month)} of ${usd(or.monthly_limit)}`} /></>}
        {!limits.length && <p className="hint">Claude reports its limits after the first request.</p>}
      </Section>
    </div>
    <Section title="Use in the last 30 days">{data.usage.last_30_days.length ? <div className="scroll"><table><thead><tr><th>Provider</th><th className="r">Runs</th><th className="r">Succeeded</th><th className="r">Tokens in</th><th className="r">Tokens out</th><th className="r">Cost</th></tr></thead><tbody>{data.usage.last_30_days.map((u: Row) =>
      <tr key={u.provider}><td>{u.provider}</td><td className="r">{count(u.runs)}</td><td className="r">{Math.round((u.ok / u.runs) * 100)}%</td><td className="r">{count(u.input_tokens)}</td><td className="r">{count(u.output_tokens)}</td><td className="r">{u.billing === "metered" ? usd(u.cost_usd) : u.billing === "subscription" ? "in your plan" : "none"}</td></tr>)}</tbody></table></div> : <Empty>Nothing has run yet.</Empty>}</Section>
    <Section title="Available models" aside={<input type="search" aria-label="Find a model" placeholder="Find a model" value={q} onChange={(e) => setQ(e.target.value)} />}>
      <p className="hint">{data.override === "auto" ? "Selection is automatic: the policies below decide." : `Everything runs on ${data.override}. Work it cannot do still goes to a model that can.`}</p>
      <div className="scroll tall"><table><thead><tr><th>Model</th><th>Can do</th><th>Billing</th><th /></tr></thead><tbody>{models.slice(0, 120).map((m: Row) =>
        <tr key={m.ref}><td><code>{m.ref}</code></td><td className="hint">{m.capabilities.map((c: string) => c.replaceAll("_", " ")).join(", ")}</td><td>{m.paid ? "paid" : m.provider === "claude" ? "Claude plan" : "free"}</td>
          <td>{m.capabilities.includes("text") && (data.override === m.ref ? <Status ok>In use</Status> : <button onClick={() => select(m.ref)}>Use this</button>)}</td></tr>)}</tbody></table></div>
      {models.length > 120 && <p className="hint">{models.length - 120} more. Narrow the search to see them.</p>}
    </Section>
    <Section title="Routing policies" aside={<a href="#/settings">Edit in Settings</a>}><div className="scroll"><table><thead><tr><th>Kind of work</th><th>Models, in order of preference</th></tr></thead><tbody>{Object.entries(data.policies as Record<string, string[]>).map(([c, refs]) => <tr key={c}><td>{c.replaceAll("_", " ")}</td><td>{refs.map((r, i) => <span key={r}>{i > 0 && ", then "}<code>{r}</code></span>)}</td></tr>)}</tbody></table></div></Section>
    <Section title="Recent decisions">{data.history.length ? <div className="scroll tall"><table><thead><tr><th>When</th><th>Model</th><th>Why</th><th>Outcome</th></tr></thead><tbody>{data.history.map((h: Row) =>
      <tr key={h.id}><td title={when(h.created)}>{ago(h.created)}</td><td><code>{h.provider}/{h.model}</code></td><td>{h.reason}</td><td><Status ok={!!h.ok}>{h.ok ? `${((h.duration_ms ?? 0) / 1000).toFixed(1)} s` : h.error.slice(0, 120)}</Status></td></tr>)}</tbody></table></div> : <Empty>Each choice of model is explained here.</Empty>}</Section>
  </Page>;
}
