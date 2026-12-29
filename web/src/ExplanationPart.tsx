import { useState } from "react";
import { askForExplanation, DEMO } from "./data";
import type { Explanation, Incident, Report } from "./data";

interface Props {
  incident: Incident;
  report: Report;
  canExplain: boolean;
  onExplained: (explanation: Explanation) => void;
  onCite: (evidence: string) => void;
}

/** What a language model wrote about the incident, limited to what the evidence supports. */
export function ExplanationPart({ incident, report, canExplain, onExplained, onCite }: Props) {
  const [state, setState] = useState<"idle" | "waiting" | { error: string }>("idle");
  const { explanation } = incident;

  if (!explanation) {
    if (DEMO || !canExplain) return null;
    const ask = () => {
      setState("waiting");
      askForExplanation(incident.id).then(
        (result) => {
          setState("idle");
          onExplained(result);
        },
        (reason: Error) => setState({ error: reason.message }),
      );
    };
    return (
      <section className="explanation">
        <button type="button" className="action" onClick={ask} disabled={state === "waiting"}>
          {state === "waiting" ? "Writing…" : "Write a summary"}
        </button>
        {typeof state === "object" && <p role="alert">{state.error}</p>}
      </section>
    );
  }

  const number = (id: string) => {
    const suspect = report.suspects.find((s) => id.startsWith(`${s.service}/`));
    return suspect === report.suspects[0] ? id.split("/").at(-1) : id;
  };
  const removed = explanation.dropped.length;
  return (
    <section className="explanation" aria-labelledby="summary">
      <h3 id="summary">Summary</h3>
      {explanation.statements.map((s) => (
        <p key={s.text}>
          {s.text}{" "}
          {s.evidence.map((id) => (
            <button key={id} type="button" className="cite" onClick={() => onCite(id)} aria-label={`Show evidence ${id}`}>
              {number(id)}
            </button>
          ))}
        </p>
      ))}
      {explanation.statements.length === 0 && <p>No statement of the model was backed by the evidence.</p>}
      {explanation.checks.length > 0 && (
        <>
          <h4>What to check next</h4>
          <ul>
            {explanation.checks.map((check) => (
              <li key={check}>{check}</li>
            ))}
          </ul>
        </>
      )}
      <p className="small">
        Written by {explanation.model}. Every number and service name in the summary was checked against the evidence
        {removed > 0 && `, and ${removed} ${removed === 1 ? "statement was" : "statements were"} removed`}. The reasoning
        and the next steps were not checked.
      </p>
    </section>
  );
}
