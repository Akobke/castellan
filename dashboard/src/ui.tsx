import { AlertTriangle, Ban, CheckCircle2, Clock, HelpCircle, Loader, Network, PauseCircle, PencilLine, X, XCircle } from "lucide-react";
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

const STATES = {
  pending: ["Queued", Clock, "quiet"], planning: ["Planning", PencilLine, "busy"], running: ["Running", Loader, "busy"],
  delegated: ["Delegated", Network, "busy"], waiting: ["Waiting", PauseCircle, "warn"], completed: ["Completed", CheckCircle2, "good"],
  failed: ["Failed", XCircle, "bad"], cancelled: ["Cancelled", Ban, "quiet"],
} as const;
const REASONS: Record<string, string> = {
  question: "Needs your answer", paused: "Paused", rate_limited: "Waiting for the usage limit to reset", auth: "Waiting for a sign-in",
  billing: "Waiting: billing limit", network: "Waiting for the network", unavailable: "Waiting for the model provider", approval: "Needs your approval", retry: "Retrying soon",
};

export function State({ state, reason }: { state: string; reason?: string }) {
  const [label, Icon, tone] = STATES[state as keyof typeof STATES] ?? [state, HelpCircle, "quiet"];
  return <span className={`state ${tone}`}><Icon size={15} aria-hidden />{(reason && state === "waiting" && REASONS[reason]) || label}</span>;
}

export function Status({ ok, off, children }: { ok: boolean; off?: boolean; children: ReactNode }) {
  const Icon = off ? Ban : ok ? CheckCircle2 : AlertTriangle;
  return <span className={`state ${off ? "quiet" : ok ? "good" : "bad"}`}><Icon size={15} aria-hidden />{children}</span>;
}

export function Page({ title, actions, children }: { title: string; actions?: ReactNode; children: ReactNode }) {
  useEffect(() => { document.title = `${title} · Castellan`; }, [title]);
  return <><header className="page-head"><h1>{title}</h1><div className="actions">{actions}</div></header>{children}</>;
}

export function Section({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return <section><div className="section-head"><h2>{title}</h2>{aside && <div className="aside">{aside}</div>}</div>{children}</section>;
}

export const Empty = ({ children }: { children: ReactNode }) => <p className="empty">{children}</p>;
export const Problem = ({ children }: { children: ReactNode }) => children ? <p className="problem" role="alert"><AlertTriangle size={16} aria-hidden /><span>{children}</span></p> : null;
export const Loading = ({ error }: { error?: string }) => error ? <Problem>{error}</Problem> : <p className="empty">Loading…</p>;

export function Meter({ label, percent, detail }: { label: string; percent: number; detail?: string }) {
  const high = percent >= 90;
  return <div className="meter">
    <div className="meter-row"><span>{label}</span><span className="num">{high && <AlertTriangle size={13} aria-label="High" />}{Math.round(percent)}%</span></div>
    <div className="track" role="meter" aria-label={label} aria-valuenow={Math.round(percent)} aria-valuemin={0} aria-valuemax={100}>
      <div className={high ? "fill high" : "fill"} style={{ width: `${Math.min(percent, 100)}%` }} /></div>
    {detail && <div className="hint">{detail}</div>}
  </div>;
}

export function Text({ children }: { children: string }) {
  return <div className="md"><Markdown remarkPlugins={[remarkGfm]}
    components={{ a: ({ node: _, ...p }) => <a {...p} target="_blank" rel="noreferrer noopener" />, table: ({ node: _, ...p }) => <div className="scroll"><table {...p} /></div> }}>{children}</Markdown></div>;
}

export function Field({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) {
  return <label className="field"><span>{label}</span>{children}{hint && <small>{hint}</small>}</label>;
}

export function Tabs<T extends string>({ value, options, onChange, label }: { value: T; options: [T, string][]; onChange: (v: T) => void; label: string }) {
  return <div className="tabs" role="group" aria-label={label}>{options.map(([v, text]) =>
    <button key={v} aria-pressed={v === value} onClick={() => onChange(v)}>{text}</button>)}</div>;
}

export function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { ref.current?.showModal(); }, []);
  return <dialog ref={ref} onClose={onClose} onClick={(e) => { if (e.target === ref.current) ref.current?.close(); }}>
    <div className="dialog"><div className="dialog-head"><h2>{title}</h2><button className="icon" aria-label="Close" onClick={() => ref.current?.close()}><X size={18} /></button></div>{children}</div>
  </dialog>;
}

// Actions: run, report the outcome, and ask first when something cannot be undone.
type Run = (work: () => Promise<unknown>, done?: string) => Promise<boolean>;
type Ask = (question: string, confirm: string) => Promise<boolean>;
const Feedback = createContext<{ run: Run; ask: Ask }>(null!);
export const useActions = () => useContext(Feedback);

export function FeedbackProvider({ children }: { children: ReactNode }) {
  const [notes, setNotes] = useState<{ id: number; text: string; bad: boolean }[]>([]);
  const [question, setQuestion] = useState<{ text: string; confirm: string; answer: (yes: boolean) => void }>();
  const note = (text: string, bad = false) => {
    const id = Date.now() + Math.random();
    setNotes((n) => [...n, { id, text, bad }]);
    setTimeout(() => setNotes((n) => n.filter((x) => x.id !== id)), bad ? 9000 : 3500);
  };
  const run: Run = async (work, done) => {
    try { const said = await work(); if (done || typeof said === "string") note(done ?? said as string); return true; } catch (e) { note((e as Error).message, true); return false; }
  };
  const ask: Ask = (text, confirm) => new Promise((answer) => setQuestion({ text, confirm, answer }));
  const settle = (yes: boolean) => { question?.answer(yes); setQuestion(undefined); };
  return <Feedback.Provider value={{ run, ask }}>
    {children}
    <div className="notes" role="status">{notes.map((n) => <div key={n.id} className={n.bad ? "note bad" : "note"}>{n.text}</div>)}</div>
    {question && <Dialog title={question.confirm} onClose={() => settle(false)}><p>{question.text}</p>
      <div className="row end"><button onClick={() => settle(false)}>Keep things as they are</button><button className="danger" onClick={() => settle(true)}>{question.confirm}</button></div></Dialog>}
  </Feedback.Provider>;
}
