import { useCallback, useEffect, useRef, useState } from "react";

// Responses are database rows; pages read the fields they need.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type Row = Record<string, any>;

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

export async function api<T = Row>(path: string, method = "GET", body?: unknown): Promise<T> {
  const form = body instanceof FormData;
  const response = await fetch(`/api/${path}`, {
    method,
    headers: { "X-Castellan": "1", ...(body !== undefined && !form ? { "Content-Type": "application/json" } : {}) },
    body: body === undefined ? undefined : form ? body : JSON.stringify(body),
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    if (response.status === 401 && path !== "login") window.dispatchEvent(new Event("signed-out"));
    throw new ApiError(response.status, typeof detail.detail === "string" ? detail.detail : `Request failed (${response.status})`);
  }
  return response.json();
}

// One event stream for the whole page.
type Listener = (event: Row) => void;
const listeners = new Set<Listener>();
let source: EventSource | null = null;
export const connection = { live: false };

export function connect() {
  source?.close();
  source = new EventSource("/api/events");
  const status = (live: boolean) => {
    if (connection.live !== live) { connection.live = live; listeners.forEach((l) => l({ type: "connection", live })); }
  };
  source.onopen = () => status(true);
  source.onerror = () => status(false);
  source.onmessage = (message) => { const event = JSON.parse(message.data); listeners.forEach((l) => l(event)); };
}
export function disconnect() { source?.close(); source = null; }

export function useEvents(handler: Listener) {
  const ref = useRef(handler);
  ref.current = handler;
  useEffect(() => {
    const listener: Listener = (event) => ref.current(event);
    listeners.add(listener);
    return () => { listeners.delete(listener); };
  }, []);
}

/** Load a path, and again when a matching event arrives, the stream reconnects, or the interval passes. */
export function useApi<T = Row>(path: string | null, refreshOn: string[] = [], everySeconds = 0) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState("");
  const timer = useRef(0);
  const latest = useRef(path);
  latest.current = path;
  const load = useCallback(async () => {
    if (!path) return;
    try {
      const result = await api<T>(path);
      if (latest.current === path) { setData(result); setError(""); }
    } catch (e) { if (latest.current === path) setError((e as Error).message); }
  }, [path]);
  useEffect(() => {
    load();
    if (!everySeconds) return;
    const id = setInterval(() => { if (!document.hidden) load(); }, everySeconds * 1000);
    return () => clearInterval(id);
  }, [load, everySeconds]);
  useEvents((event) => {
    if ((event.type === "connection" && event.live) || refreshOn.some((t) => event.type.startsWith(t))) {
      clearTimeout(timer.current);
      timer.current = window.setTimeout(load, 250);
    }
  });
  return { data, error, reload: load, setData };
}

export function useRoute(): string[] {
  const read = () => location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  const [route, setRoute] = useState(read);
  useEffect(() => {
    const change = () => setRoute(read());
    addEventListener("hashchange", change);
    return () => removeEventListener("hashchange", change);
  }, []);
  return route;
}

export function ago(ts?: number | null): string {
  if (!ts) return "never";
  const s = Date.now() / 1000 - ts;
  if (s < 0) return `in ${span(-s)}`;
  return s < 45 ? "just now" : `${span(s)} ago`;
}
export function span(s: number): string {
  if (s < 90) return `${Math.round(s)} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  if (s < 129600) return `${Math.round(s / 3600)} h`;
  return `${Math.round(s / 86400)} d`;
}
export const when = (ts?: number | null) => ts ? new Date(ts * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "–";
export const bytes = (n: number) => n > 1e9 ? `${(n / 1e9).toFixed(1)} GB` : n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.round(n / 1e3)} kB`;
export const count = (n?: number | null) => n == null ? "–" : new Intl.NumberFormat([], { notation: n > 99999 ? "compact" : "standard" }).format(n);
export const usd = (n?: number | null) => `$${(n ?? 0).toFixed(n && n < 0.1 ? 4 : 2)}`;
