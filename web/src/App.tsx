import { useCallback, useEffect, useState } from "react";
import { Accuracy } from "./Accuracy";
import { DEMO, getIncident, getStatus, listIncidents, subscribe } from "./data";
import type { Incident, IncidentRow, Status } from "./data";
import { clock, day, duration } from "./format";
import { IncidentPage } from "./IncidentPage";

type View = { page: "incident"; id: number } | { page: "accuracy" } | { page: "home" };

function readView(): View {
  const [, page, id] = location.hash.split("/");
  if (page === "accuracy") return { page };
  if (page === "incident" && Number(id)) return { page, id: Number(id) };
  return { page: "home" };
}

export function App() {
  const [view, setView] = useState(readView);
  const [rows, setRows] = useState<IncidentRow[] | null>(null);
  const [incident, setIncident] = useState<Incident | null>(null);
  const [status, setStatus] = useState<Status | null>(null);
  const [connected, setConnected] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    const onHash = () => setView(readView());
    addEventListener("hashchange", onHash);
    return () => removeEventListener("hashchange", onHash);
  }, []);

  const refreshList = useCallback(() => {
    listIncidents().then(
      (found) => {
        setRows(found);
        setError("");
      },
      (reason: Error) => setError(reason.message),
    );
    if (!DEMO) getStatus().then(setStatus, () => {});
  }, []);

  // Without a choice in the address, show the newest incident. In the demo, the first recording.
  const shown = view.page === "incident" ? view.id : view.page === "home" ? rows?.[0]?.id : undefined;

  const refreshIncident = useCallback(() => {
    if (shown === undefined) return;
    getIncident(shown).then(setIncident, (reason: Error) => {
      setIncident(null);
      setError(reason.message);
    });
  }, [shown]);

  useEffect(refreshList, [refreshList]);
  useEffect(refreshIncident, [refreshIncident]);
  useEffect(
    () =>
      subscribe((id) => {
        refreshList();
        if (id === null || id === shown) refreshIncident();
      }, setConnected),
    [shown, refreshList, refreshIncident],
  );
  useEffect(() => {
    if (DEMO) return;
    const timer = setInterval(() => getStatus().then(setStatus, () => {}), 10_000);
    return () => clearInterval(timer);
  }, []);

  return (
    <div className="layout">
      <header className="side">
        <h1>
          <a href="#/">Culprit</a>
        </h1>
        <p className="tagline">
          {DEMO ? "Finds the service that caused an outage. These six were recorded for a public benchmark." : <Feed status={status} />}
        </p>
        <nav aria-label="Incidents">
          <ul className="incidents">
            {rows?.map((row) => (
              <li key={row.id}>
                <a href={`#/incident/${row.id}`} aria-current={shown === row.id ? "page" : undefined}>
                  <Row row={row} />
                </a>
              </li>
            ))}
          </ul>
          <a className="accuracy-link" href="#/accuracy" aria-current={view.page === "accuracy" ? "page" : undefined}>
            How often is it right?
          </a>
        </nav>
      </header>
      <main>
        {!connected && (
          <p className="notice" role="status">
            Live updates are interrupted. Reconnecting…
          </p>
        )}
        {error && (
          <p className="notice" role="alert">
            {error}
          </p>
        )}
        {view.page === "accuracy" ? (
          <Accuracy />
        ) : incident && incident.id === shown ? (
          <IncidentPage
            key={incident.id}
            incident={incident}
            canExplain={status?.explain ?? false}
            onExplained={(explanation) => setIncident({ ...incident, explanation })}
          />
        ) : (
          rows?.length === 0 && <Empty status={status} />
        )}
      </main>
    </div>
  );
}

function Row({ row }: { row: IncidentRow }) {
  if (row.answer) {
    return (
      <>
        <strong>{row.title}</strong>
        <span>{row.answer.fault}</span>
      </>
    );
  }
  const lasted = row.resolved_at && duration(row.resolved_at - row.started_at);
  return (
    <>
      <strong>{row.suspect ?? row.title}</strong>
      <span>
        {day(row.started_at)}, {clock(row.started_at)}
        {lasted ? `, ${lasted}` : ""}
      </span>
      {!row.resolved_at && <span className="open">Still open</span>}
    </>
  );
}

function Feed({ status }: { status: Status | null }) {
  if (!status) return null;
  if (!status.newest) return <>No telemetry yet</>;
  const services = `${status.services} ${status.services === 1 ? "service" : "services"}`;
  return (
    <>
      Watching {services}. Newest data: {clock(status.newest)}
    </>
  );
}

function Empty({ status }: { status: Status | null }) {
  return (
    <div className="empty">
      <h2>No incidents</h2>
      {status?.newest ? (
        <p>Telemetry is arriving. An incident appears here when an alert comes in or users are affected.</p>
      ) : (
        <p>
          No telemetry has arrived yet. Send OpenTelemetry metrics to the Kafka topic <code>otlp_metrics</code>, or play a
          recorded outage with <code>culprit replay train-ticket-order-delay</code>.
        </p>
      )}
    </div>
  );
}
