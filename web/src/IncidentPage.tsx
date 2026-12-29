import { useState } from "react";
import { ConnectionMap } from "./ConnectionMap";
import type { Confidence, Explanation, Incident, Report, Suspect } from "./data";
import { EvidenceChart } from "./EvidenceChart";
import { ExplanationPart } from "./ExplanationPart";
import { clock, day, duration } from "./format";
import confidence from "../../bench/results/confidence.json";
import realism from "../../bench/results/realism-held-out.json";

interface Props {
  incident: Incident;
  canExplain: boolean;
  onExplained: (explanation: Explanation) => void;
}

export function IncidentPage({ incident, canExplain, onExplained }: Props) {
  const ages = Object.keys(incident.reports ?? {}).map(Number);
  const [age, setAge] = useState(ages.at(-1));
  const [selected, setSelected] = useState<string | null>(null);
  const report = incident.reports ? incident.reports[String(age)] : incident.report;

  if (!report) {
    return (
      <>
        <Facts incident={incident} />
        <h2 className="verdict">{incident.title}</h2>
        <p>Collecting the first 30 seconds of telemetry before naming a suspect.</p>
      </>
    );
  }
  if ("problem" in report) {
    return (
      <>
        <Facts incident={incident} />
        <h2 className="verdict">{incident.title}</h2>
        <p>{report.problem}</p>
      </>
    );
  }
  const first = report.suspects[0];
  if (!first) {
    return (
      <>
        <Facts incident={incident} />
        <h2 className="verdict">No suspect</h2>
        <p>No service changed enough to stand out from its normal ups and downs.</p>
      </>
    );
  }
  const suspect = report.suspects.find((s) => s.service === selected) ?? first;
  const isLatest = age === ages.at(-1);

  return (
    <article>
      <Facts incident={incident} />
      {ages.length > 0 && (
        <fieldset className="ages">
          <legend>What it knew after</legend>
          {ages.map((a) => (
            <label key={a}>
              <input type="radio" name="age" checked={a === age} onChange={() => setAge(a)} />
              <span>{duration(a)}</span>
            </label>
          ))}
        </fieldset>
      )}
      <Verdict report={report} />
      {incident.answer && (
        <p className={first.service === incident.answer.service ? "truth right" : "truth wrong"}>
          <span aria-hidden="true">{first.service === incident.answer.service ? "✓" : "✗"}</span>
          {first.service === incident.answer.service ? " Right. " : " Wrong. "}
          The recording is of {incident.answer.fault} in <b>{incident.answer.service}</b>.
        </p>
      )}

      <div className="columns">
        <section aria-labelledby="suspects">
          <h3 id="suspects">Suspects</h3>
          <p className="small">By weight of the evidence</p>
          <Suspects report={report} current={suspect} onSelect={setSelected} />
        </section>
        <section className="case" aria-label={`Evidence against ${suspect.service}`}>
          <h3>Evidence against {suspect.service}</h3>
          <ConnectionMap report={report} suspect={suspect} onSelect={setSelected} />
          <ol className="evidence">
            {suspect.evidence.map((item, i) => (
              <li key={item.id} id={item.id}>
                <EvidenceChart evidence={item} startedAt={report.started_at} number={i + 1} />
              </li>
            ))}
          </ol>
        </section>
      </div>

      {isLatest && (
        <ExplanationPart
          incident={incident}
          report={report}
          canExplain={canExplain}
          onExplained={onExplained}
          onCite={(id) => {
            setSelected(id.slice(0, id.lastIndexOf("/")));
            // The evidence of another suspect is only on the page after the next render.
            requestAnimationFrame(() => requestAnimationFrame(() => showEvidence(id)));
          }}
        />
      )}
    </article>
  );
}

function showEvidence(id: string) {
  const target = document.getElementById(id);
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  target?.scrollIntoView({ block: "center", behavior: calm ? "auto" : "smooth" });
  target?.classList.add("cited");
  setTimeout(() => target?.classList.remove("cited"), 1600);
}

function Facts({ incident }: { incident: Incident }) {
  const { started_at, detected_at, resolved_at, source } = incident;
  if (source === "recording") return <p className="facts">{incident.title}, recorded outage</p>;
  const parts = [incident.title, `started ${day(started_at)} at ${clock(started_at)}`];
  if (detected_at > started_at) parts.push(`noticed ${duration(detected_at - started_at)} later`);
  parts.push(resolved_at ? `over after ${duration(resolved_at - started_at)}` : "still open");
  if (incident.alerts.length > 1) parts.push(`${incident.alerts.length} alerts`);
  return <p className="facts">{parts.join(", ")}</p>;
}

function Verdict({ report }: { report: Report }) {
  const [first, second] = report.suspects;
  const name = first!.service;
  const lead: Record<Confidence, string> = {
    clear: "It is far ahead of every other suspect.",
    likely: `It is ahead of ${second?.service ?? "the others"}, but not by much.`,
    close: `${second?.service ?? "Another service"} is almost as likely.`,
    none: "",
  };
  return (
    <>
      <h2 className="verdict">
        <mark>{name}</mark> {report.confidence === "close" ? "may have caused this" : "most likely caused this"}
      </h2>
      <p className="lead">
        {lead[report.confidence]} {trackRecord(report)}
      </p>
    </>
  );
}

/** How often the first suspect was right in the benchmark, for reports like this one. */
function trackRecord(report: Report): string {
  const seconds = report.seconds_of_data + 10; // the last value covers ten seconds itself
  const early = [30, 60, 120].findLast((s) => seconds >= s);
  if (seconds < 240 && early) {
    const right = realism[`${early} s of data` as keyof typeof realism].ac1;
    return `But this is based on ${duration(seconds)} of data, and after ${duration(early)} the first suspect was right in only ${Math.round(right * 100)}% of our tests.`;
  }
  const like = (confidence["held-out"] as Record<string, { cases: number; right: number }>)[report.confidence];
  if (!like) return "";
  return `In our tests, the first suspect was right in ${Math.round(like.right * 100)}% of the outages with a lead like this.`;
}

function Suspects({ report, current, onSelect }: { report: Report; current: Suspect; onSelect: (s: string) => void }) {
  const top = report.suspects[0]!.score;
  return (
    <ol className="suspects">
      {report.suspects.map((s) => (
        <li key={s.service}>
          <button type="button" aria-pressed={s === current} onClick={() => onSelect(s.service)}>
            <span className="name">{s.service}</span>
            <span className="bar" aria-hidden="true">
              <span style={{ width: `${(s.score / top) * 100}%` }} />
            </span>
            <span className="score">{s.score.toFixed(1)}</span>
          </button>
        </li>
      ))}
    </ol>
  );
}
