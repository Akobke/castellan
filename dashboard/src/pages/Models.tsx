import { useState } from "react";
import { Approvals } from "./Approvals";
import { ago, api, count, usd, useApi, useEvents, when, type Row } from "../api";
import { Empty, Loading, Meter, Page, Section, Status, useActions } from "../ui";

const NAMES: Record<string, string> = { openrouter: "OpenRouter", anthropic: "Anthropic API" };

export function Models() {
  const { data, error, reload } = useApi("models", ["settings", "approval"], 30);
  const { run } = useActions();
  const [q, setQ] = useState("");
  const pending = useApi<Row[]>("approvals", ["approval"]);
  if (!data) return <Page title="Models"><Loading error={error} /></Page>;
  const select = (ref: string) => run(async () => { await api("models/select", "POST", { ref }); reload(); }, ref === "auto" ? "Automatic selection is on" : `Now using ${ref}`);
  const models = data.models.filter((m: Row) => m.ref.toLowerCase().includes(q.toLowerCase()));
  const plans: Row[] = data.usage.plans, metered = Object.entries(data.usage.metered) as [string, Row][];
  const billing = (action: string) => run(async () => { const r = await api(`providers/anthropic/${action}`, "POST"); reload(); pending.reload(); return r.message; });
  return <Page title="Models" actions={<><button onClick={() => run(async () => { await api("providers/refresh", "POST"); reload(); }, "Providers checked")}>Check providers</button>{data.model !== "auto" && <button className="primary" onClick={() => select("auto")}>Back to automatic</button>}</>}>
    <div className="split">
      <Section title="Providers"><div className="lines">{data.providers.map((p: Row) => <div className="line top" key={p.name}><Status ok={p.ok} off={p.kind === "disabled"}>{p.name}</Status>
        <span className="grow hint">{p.detail}{p.reset_at ? `, resets ${ago(p.reset_at)}` : ""}</span><span className="hint wide">{{ subscription: "your plan", local: "free, local", metered: "pay per use" }[p.billing as "local"]}</span>{["claude", "chatgpt"].includes(p.name) && p.kind !== "disabled" && <SignIn name={p.name} ok={p.ok} done={reload} />}</div>)}</div></Section>
      <Section title="Limits">
        {plans.map((p) => p.percent != null ? <Meter key={p.provider + p.window} label={`${p.label} plan${p.window ? `, ${p.window} window` : ""}`} percent={p.percent} detail={[p.resets_at && `resets ${ago(p.resets_at)}`, p.seen && `reported ${ago(p.seen)}`].filter(Boolean).join(", ")} />
          : <p className="hint" key={p.provider + p.window}>{p.label} plan: within its limits{p.resets_at ? `. The current window resets ${ago(p.resets_at)}` : ""}. No share is reported yet.</p>)}
        {metered.filter(([n]) => n === "openrouter" || data.api_billing).map(([n, or]) => <div key={n}><Meter label={`${NAMES[n]} today`} percent={or.daily_limit ? (or.day / or.daily_limit) * 100 : 0} detail={`${usd(or.day)} of ${usd(or.daily_limit)}`} />
          <Meter label={`${NAMES[n]} this month`} percent={or.monthly_limit ? (or.month / or.monthly_limit) * 100 : 0} detail={`${usd(or.month)} of ${usd(or.monthly_limit)}`} /></div>)}
        {!plans.some((p) => p.provider === "claude") && <p className="hint">Claude reports its limits after the first request.</p>}
      </Section>
    </div>
    <Approvals items={(pending.data ?? []).filter((a) => a.kind === "enable_api_billing")} onChange={() => { pending.reload(); reload(); }} />
    <Section title="Anthropic API billing" aside={data.api_billing ? <button onClick={() => billing("disable")}>Turn off</button> : <button onClick={() => billing("enable")}>Ask to turn on</button>}>
      <Status ok={!!data.api_billing} off={!data.api_billing}>{data.api_billing ? `On since ${when(data.api_billing.at)}` : "Off"}</Status>
      <p className="hint prose">Charges per use, separate from your Claude plan. It needs an API key under Settings and your confirmation. Nothing switches to it by itself, also not when the plan's limit is reached.</p></Section>
    {data.overrides.length > 0 && <Section title="Exceptions"><div className="scroll"><table><thead><tr><th>Where</th><th>Setting</th><th>Value</th><th>Ends</th></tr></thead><tbody>{data.overrides.map((o: Row) => <tr key={o.scope + o.path}><td>{o.scope.replace(":", " ")}</td><td>{o.path}</td><td><code>{String(o.value)}</code></td><td>{o.expires ? ago(o.expires) : "when you change it"}</td></tr>)}</tbody></table></div></Section>}
    <Section title="Use in the last 30 days">{data.usage.last_30_days.length ? <div className="scroll"><table><thead><tr><th>Provider</th><th className="r">Runs</th><th className="r">Succeeded</th><th className="r">Tokens in</th><th className="r">Tokens out</th><th className="r">Cost</th></tr></thead><tbody>{data.usage.last_30_days.map((u: Row) =>
      <tr key={u.provider}><td>{u.provider}</td><td className="r">{count(u.runs)}</td><td className="r">{Math.round((u.ok / u.runs) * 100)}%</td><td className="r">{count(u.input_tokens)}</td><td className="r">{count(u.output_tokens)}</td><td className="r">{u.billing === "metered" ? usd(u.cost_usd) : u.billing === "subscription" ? "in your plan" : "none"}</td></tr>)}</tbody></table></div> : <Empty>Nothing has run yet.</Empty>}</Section>
    <Section title="Available models" aside={<input type="search" aria-label="Find a model" placeholder="Find a model" value={q} onChange={(e) => setQ(e.target.value)} />}>
      <p className="hint">{data.model === "auto" ? "Selection is automatic: the policies below decide." : `Everything runs on ${data.model}. Work it cannot do still goes to a model that can.`}</p>
      <div className="scroll tall"><table><thead><tr><th>Model</th><th>Can do</th><th>Billing</th><th /></tr></thead><tbody>{models.slice(0, 120).map((m: Row) =>
        <tr key={m.ref}><td><code>{m.ref}</code></td><td className="hint">{m.capabilities.map((c: string) => c.replaceAll("_", " ")).join(", ")}</td><td>{m.paid ? "paid" : m.provider === "claude" ? "Claude plan" : m.provider === "chatgpt" ? "ChatGPT plan" : "free"}</td>
          <td>{m.capabilities.includes("text") && (data.model === m.ref ? <Status ok>In use</Status> : <button onClick={() => select(m.ref)}>Use this</button>)}</td></tr>)}</tbody></table></div>
      {models.length > 120 && <p className="hint">{models.length - 120} more. Narrow the search to see them.</p>}
    </Section>
    <Section title="Routing policies" aside={<a href={`#/settings/files/${encodeURIComponent("providers/routing.yaml")}`}>Edit the file</a>}><div className="scroll"><table><thead><tr><th>Kind of work</th><th>Models, in order of preference</th></tr></thead><tbody>{Object.entries(data.policies as Record<string, string[]>).map(([c, refs]) => <tr key={c}><td>{c.replaceAll("_", " ")}</td><td>{refs.map((r, i) => <span key={r}>{i > 0 && ", then "}<code>{r}</code></span>)}</td></tr>)}</tbody></table></div></Section>
    <Section title="Recent decisions">{data.history.length ? <div className="scroll tall"><table><thead><tr><th>When</th><th>Model</th><th>Why</th><th>Outcome</th></tr></thead><tbody>{data.history.map((h: Row) =>
      <tr key={h.id}><td title={when(h.created)}>{ago(h.created)}</td><td><code>{h.provider}/{h.model}</code></td><td>{h.reason}</td><td><Status ok={!!h.ok}>{h.ok ? `${((h.duration_ms ?? 0) / 1000).toFixed(1)} s` : h.error.slice(0, 120)}</Status></td></tr>)}</tbody></table></div> : <Empty>Each choice of model is explained here.</Empty>}</Section>
  </Page>;
}

/** Signs in to a plan with the provider's own program on the host. The owner signs in on the provider's page. */
function SignIn({ name, ok, done }: { name: string; ok: boolean; done: () => void }) {
  const [flow, setFlow] = useState<Row>();
  const [code, setCode] = useState("");
  const { run } = useActions();
  useEvents((e) => { if (e.type === "signin" && e.provider === name && flow) { setFlow(undefined); setCode(""); done(); } });
  if (!flow) return <button className={ok ? "" : "primary"} onClick={() => run(async () => setFlow(await api(`signin/${name}`, "POST")))}>{ok ? "Sign in again" : "Sign in"}</button>;
  return <div className="signin">
    <p>Open <a href={flow.url} target="_blank" rel="noreferrer">{flow.label}'s sign-in page</a> and sign in with the account that has your plan.{flow.needs_code ? " Then paste the code it shows." : " Enter this code there:"}</p>
    {flow.needs_code ? <form className="row" onSubmit={(e) => { e.preventDefault(); run(async () => (await api(`signin/${name}/code`, "POST", { code })).message); }}>
      <input aria-label="Code from the sign-in page" autoComplete="off" value={code} onChange={(e) => setCode(e.target.value)} /><button className="primary" disabled={!code.trim()}>Finish</button></form>
      : <><code className="bigcode">{flow.user_code}</code><p className="hint">This page updates by itself when it worked. If the code is refused, turn on device code sign-in in ChatGPT under Settings, Security.</p></>}
    <button onClick={() => run(async () => { await api(`signin/${name}`, "DELETE"); setFlow(undefined); })}>Cancel</button>
  </div>;
}
