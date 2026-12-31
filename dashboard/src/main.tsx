import { StrictMode, useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, connect, connection, disconnect, useEvents, useRoute, type Row } from "./api";
import { Logo } from "./Logo";
import { Agents } from "./pages/Agents";
import { Chat } from "./pages/Chat";
import { ConversationDetail, Conversations } from "./pages/Conversations";
import { Logs } from "./pages/Logs";
import { Memory } from "./pages/Memory";
import { Models } from "./pages/Models";
import { Overview } from "./pages/Overview";
import { ProjectDetail, Projects } from "./pages/Projects";
import { Schedule } from "./pages/Schedule";
import { Settings } from "./pages/Settings";
import { Servers } from "./pages/Servers";
import { Skills } from "./pages/Skills";
import { System } from "./pages/System";
import { TaskDetail, Tasks } from "./pages/Tasks";
import "./style.css";
import { Field, FeedbackProvider, Problem } from "./ui";

const NAV = [
  ["", "Overview", Overview], ["chat", "Chat", Chat], ["tasks", "Tasks", Tasks],
  ["conversations", "Conversations", Conversations], ["projects", "Projects", Projects],
  ["agents", "Agents", Agents], ["schedule", "Schedule", Schedule], ["models", "Models", Models],
  ["memory", "Memory", Memory], ["skills", "Skills", Skills], ["servers", "Servers", Servers], ["system", "System", System],
  ["logs", "Logs", Logs], ["settings", "Settings", Settings],
] as const;

const DETAIL: Record<string, typeof TaskDetail> = { tasks: TaskDetail, conversations: ConversationDetail, projects: ProjectDetail };

function Login({ session, onDone }: { session: Row; onDone: () => void }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  return <main className="login"><form onSubmit={async (e) => {
    e.preventDefault();
    try { await api("login", "POST", { password }); onDone(); } catch (x) { setError((x as Error).message); }
  }}>
    <Logo /><h1>{session.name}</h1>
    {session.configured ? <>
      <Field label="Password"><input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoFocus autoComplete="current-password" /></Field>
      <Problem>{error}</Problem><button className="primary" disabled={!password}>Sign in</button>
    </> : <p>No password is set yet. On the host, run <code>castellan set-password</code>, then restart the service.</p>}
  </form></main>;
}

function App() {
  const [session, setSession] = useState<Row>();
  const [live, setLive] = useState(connection.live);
  const [menu, setMenu] = useState(false);
  const route = useRoute();
  const refresh = useCallback(() => api("session").then(setSession).catch(() => setTimeout(refresh, 3000)), []);
  useEffect(() => { refresh(); }, [refresh]);
  useEffect(() => {
    const out = () => { disconnect(); setSession((s) => s && { ...s, authenticated: false }); };
    addEventListener("signed-out", out);
    return () => removeEventListener("signed-out", out);
  }, []);
  useEffect(() => { if (session?.authenticated) connect(); }, [session?.authenticated]);
  useEffect(() => { setMenu(false); window.scrollTo(0, 0); }, [route.join("/")]);
  useEvents((e) => { if (e.type === "connection") setLive(e.live); });

  if (!session) return <main className="login"><p>Connecting…</p></main>;
  if (!session.authenticated) return <Login session={session} onDone={refresh} />;
  const page = NAV.find(([path]) => path === (route[0] ?? "")) ?? NAV[0];
  const Current = page[2], Detail = DETAIL[page[0]];
  return <div className="shell">
    <nav className={menu ? "open" : ""} aria-label="Main">
      <div className="brand"><img src="/icon.svg" alt="" width={22} height={22} /><strong>{session.name}</strong>
        <button className="icon menu" aria-label="Menu" aria-expanded={menu} onClick={() => setMenu(!menu)}>≡</button></div>
      <div className="links">
        {NAV.map(([path, label]) => <a key={path} href={`#/${path}`} aria-current={path === page[0] ? "page" : undefined}>{label}</a>)}
        <button className="signout" onClick={() => api("logout", "POST").then(() => { disconnect(); refresh(); })}>Sign out</button>
      </div>
    </nav>
    <main>{!live && <p className="offline" role="status">Not connected to the agent. Reconnecting…</p>}
      {page[0] in DETAIL && route[1] ? <Detail key={route[1]} id={route[1]} /> : <Current />}</main>
  </div>;
}

createRoot(document.getElementById("root")!).render(<StrictMode><FeedbackProvider><App /></FeedbackProvider></StrictMode>);
