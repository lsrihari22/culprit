import crash from "../../bench/results/crash.json";
import control from "../../bench/results/crash-control.json";
import summary from "../../bench/results/held-out-summary.json";
import realism from "../../bench/results/realism-held-out.json";

const share = (value: number) => `${Math.round(value * 100)}%`;
const count = (value: number) => value.toLocaleString("en");

const DATASETS: [keyof typeof summary.datasets, system: string, data: string][] = [
  ["RE1-SS", "Sock Shop", "metrics only"],
  ["RE2-SS", "Sock Shop", "metrics and logs"],
  ["RE3-SS", "Sock Shop", "bugs in the code"],
  ["RE1-TT", "Train Ticket", "metrics only"],
  ["RE2-TT", "Train Ticket", "metrics, logs and traces"],
  ["RE3-TT", "Train Ticket", "bugs in the code"],
];
const AGES: [keyof typeof realism, string][] = [
  ["30 s of data", "30 s"],
  ["60 s of data", "1 min"],
  ["120 s of data", "2 min"],
  ["300 s of data", "5 min"],
  ["600 s of data", "10 min"],
];

export function Accuracy() {
  const { all, datasets } = summary;
  const metricsOnly = [datasets["RE1-SS"], datasets["RE1-TT"]];
  const metricsOnlyCases = metricsOnly.reduce((sum, set) => sum + set.cases, 0);
  const onMetricsOnly = (method: "culprit" | "baro") =>
    metricsOnly.reduce((sum, set) => sum + set[method].ac1 * set.cases, 0) / metricsOnlyCases;
  return (
    <article className="accuracy">
      <h2 className="verdict">
        Right on the first try in {share(all.culprit.ac1)} of {all.cases} outages
      </h2>
      <p className="lead">
        The outages come from <a href="https://github.com/phamquiluan/RCAEval">RCAEval</a>, a public benchmark in which
        faults were injected into two demo shops and the telemetry was recorded. The ranking was designed on a third
        system, and then run on these two without any changes. BARO, a published method that reads only
        metrics, was right in {share(all.baro.ac1)}. The true cause was among Culprit’s first three suspects in{" "}
        {share(all.culprit.ac3)}.
      </p>

      <section>
        <h3>First suspect right, by system and kind of outage</h3>
        <p className="legend" aria-hidden="true">
          <span className="ours">Culprit</span>
          <span className="theirs">BARO</span>
        </p>
        <table className="bars">
          <thead className="sr-only">
            <tr>
              <th scope="col">Outages</th>
              <th scope="col">Culprit</th>
              <th scope="col">BARO</th>
            </tr>
          </thead>
          <tbody>
            {DATASETS.map(([id, system, data]) => (
              <tr key={id}>
                <th scope="row">
                  {system}, {data} <small>{datasets[id].cases} outages</small>
                </th>
                <Bar value={datasets[id].culprit.ac1} kind="ours" />
                <Bar value={datasets[id].baro.ac1} kind="theirs" />
              </tr>
            ))}
          </tbody>
        </table>
        <p>
          <b>Is that a fair comparison?</b> Only partly. BARO reads nothing but metrics, while Culprit also reads logs and
          traces where they were recorded. On the {metricsOnlyCases} outages where metrics are all there is, Culprit is right
          in {share(onMetricsOnly("culprit"))} and BARO in {share(onMetricsOnly("baro"))}. The benchmark also has a version of
          BARO that reads logs and traces, which has not been tested here.
        </p>
        <p>
          <b>Where it loses.</b> For bugs in Train Ticket’s code, BARO is clearly better. Most of Culprit’s misses there
          are outages of the login service. The services that depend on it report errors loudly, while the login service
          itself looks healthy and the traces do not mark its calls as failed. Culprit follows the noise and blames a
          neighbour.
        </p>
      </section>

      <section>
        <h3>How long it needs</h3>
        <p>First suspect right, by how much telemetry there was since the outage began.</p>
        <table className="bars ages-table">
          <tbody>
            {AGES.map(([key, label]) => (
              <tr key={key}>
                <th scope="row">{label}</th>
                <Bar value={realism[key].ac1} kind="ours" />
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section>
        <h3>No telemetry lost, none counted twice</h3>
        <p>
          Consumers were killed at random while they worked through a backlog, then every message was checked. The second
          row is the same consumer with Kafka’s default way of remembering its position.
        </p>
        <div className="scroll">
          <table className="plain">
            <thead>
              <tr>
                <th scope="col">Consumer</th>
                <th scope="col">Messages</th>
                <th scope="col">Kills</th>
                <th scope="col">Lost</th>
                <th scope="col">Counted twice</th>
              </tr>
            </thead>
            <tbody>
              {[
                ["Culprit", crash] as const,
                ["Kafka defaults", control] as const,
              ].map(([name, r]) => (
                <tr key={name}>
                  <th scope="row">{name}</th>
                  <td>{count(r.messages)}</td>
                  <td>{r.kills}</td>
                  <td>{count(r.lost)}</td>
                  <td>{count(r.counted_twice)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h3>What this does not show</h3>
        <ul>
          <li>The faults were injected into demo systems. Real outages are messier, and can have more than one cause.</li>
          <li>The benchmark says when each fault began. In production that time comes from an alert, and can be off.</li>
          <li>Culprit names a service, not the line of code or the change that broke it.</li>
        </ul>
      </section>
    </article>
  );
}

function Bar({ value, kind }: { value: number; kind: "ours" | "theirs" }) {
  return (
    <td className={kind}>
      <span className="track" aria-hidden="true">
        {value > 0 && <span style={{ width: `${value * 100}%` }} />}
      </span>
      <span className="value">{share(value)}</span>
    </td>
  );
}
