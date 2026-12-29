/** Types of the API, and where the page gets its data: a running Culprit, or recorded outages for the demo. */

export type Kind = "metric" | "delay" | "errors" | "logs";
export type Confidence = "clear" | "likely" | "close" | "none";
export type Point = [seconds: number, value: number | null];

export interface Evidence {
  id: string;
  kind: Kind;
  signal: string;
  text: string;
  before: number;
  after: number;
  weight: number;
  connections: string[];
  points: Point[];
}

export interface Suspect {
  service: string;
  score: number;
  evidence: Evidence[];
}

export interface Connection {
  caller: string;
  callee: string;
  gap_before: number | null;
  gap_after: number | null;
  errors_before: number;
  errors_after: number;
}

export interface Report {
  started_at: number;
  seconds_of_data: number;
  suspects: Suspect[];
  confidence: Confidence;
  services: string[];
  connections: Connection[];
}

export interface Explanation {
  model: string;
  statements: { text: string; evidence: string[] }[];
  dropped: { text: string; reason: string }[];
  checks: string[];
}

export interface IncidentRow {
  id: number;
  title: string;
  source: "detector" | "alert" | "recording";
  started_at: number;
  detected_at: number;
  resolved_at: number | null;
  suspect: string | null;
  confidence: Confidence | null;
  answer?: Answer;
}

/** What was really broken. Only known for recordings, where the fault was injected on purpose. */
export interface Answer {
  service: string;
  fault: string;
  case: string;
}

export interface Incident extends Omit<IncidentRow, "suspect" | "confidence"> {
  report: Report | { problem: string } | null;
  /** The report as it looked this many seconds after the start. Only in recordings. */
  reports?: Record<string, Report>;
  explanation: Explanation | null;
  alerts: string[];
}

export interface Status {
  newest: number | null;
  messages: number;
  services: number;
  explain: boolean;
}

export const DEMO = import.meta.env.MODE === "demo";

async function fetchJson<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await fetch(url, options);
  if (!response.ok) {
    const body = (await response.json().catch(() => ({}))) as { detail?: unknown };
    throw new Error(typeof body.detail === "string" ? body.detail : `The server answered with ${response.status}`);
  }
  return response.json() as Promise<T>;
}

export const listIncidents = () => fetchJson<IncidentRow[]>(DEMO ? "recorded/index.json" : "api/incidents");
export const getIncident = (id: number) => fetchJson<Incident>(DEMO ? `recorded/${id}.json` : `api/incidents/${id}`);
export const getStatus = () => fetchJson<Status>("api/status");
export const askForExplanation = (id: number) =>
  fetchJson<Explanation>(`api/incidents/${id}/explain`, { method: "POST" });

/** Calls back with the id of every incident that changes, and with null after a lost connection is back. */
export function subscribe(onChange: (id: number | null) => void, onState: (connected: boolean) => void): () => void {
  if (DEMO) return () => {};
  const stream = new EventSource("api/stream");
  let lost = false;
  stream.addEventListener("incident", (event) => onChange(Number((event as MessageEvent<string>).data)));
  stream.onopen = () => {
    onState(true);
    if (lost) onChange(null);
    lost = false;
  };
  stream.onerror = () => {
    lost = true;
    onState(false);
  };
  return () => stream.close();
}
