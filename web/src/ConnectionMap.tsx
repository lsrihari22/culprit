import type { Connection, Report, Suspect } from "./data";
import { milliseconds, percent } from "./format";

const ROW = 30;
const LIMIT = 9; // per side
const LABEL = 118; // room in the middle of a line for what changed

interface Line extends Connection {
  name: string;
  other: string;
  change: string;
}

interface Props {
  report: Report;
  suspect: Suspect;
  onSelect: (service: string) => void;
}

/** The suspect in the middle, who calls it on the left and what it calls on the right. Affected calls are red. */
export function ConnectionMap({ report, suspect, onSelect }: Props) {
  const me = suspect.service;
  const slow = new Set(suspect.evidence.find((e) => e.kind === "delay")?.connections);
  const failing = new Set(suspect.evidence.find((e) => e.kind === "errors")?.connections);

  const lines = report.connections
    .filter((c) => (c.caller === me) !== (c.callee === me))
    .map((c): Line => {
      const name = `${c.caller}>${c.callee}`;
      const added = (c.gap_after ?? 0) - (c.gap_before ?? 0);
      const changes = [
        slow.has(name) && `+${milliseconds(added)}`,
        failing.has(name) && `${percent(c.errors_after)} fail`,
      ].filter(Boolean);
      return { ...c, name, other: c.caller === me ? c.callee : c.caller, change: changes.join(", ") };
    })
    .sort((a, b) => Number(!!b.change) - Number(!!a.change) || a.other.localeCompare(b.other));
  if (!lines.length) return null;

  const affected = lines.filter((l) => l.change).length;
  const sides = [lines.filter((l) => l.callee === me), lines.filter((l) => l.caller === me)] as const;
  const rows = Math.max(...sides.map((side) => Math.min(side.length, LIMIT + 1)), 1);
  const height = rows * ROW;
  const known = new Set(report.suspects.map((s) => s.service));

  return (
    <figure className="map">
      <figcaption>
        {affected
          ? `Calls to and from ${me}. Red ones got slower or started to fail.`
          : `Calls to and from ${me} look normal, so the trouble shows inside the service itself.`}
      </figcaption>
      <div className="map-grid" style={{ height }}>
        <Names side="left" lines={sides[0]} rows={rows} known={known} onSelect={onSelect} />
        <Lines side="left" lines={sides[0]} height={height} rows={rows} />
        <strong className={affected ? "centre affected" : "centre"}>{me}</strong>
        <Lines side="right" lines={sides[1]} height={height} rows={rows} />
        <Names side="right" lines={sides[1]} rows={rows} known={known} onSelect={onSelect} />
      </div>
    </figure>
  );
}

function place(index: number, count: number, rows: number): number {
  return (rows * ROW - count * ROW) / 2 + index * ROW + ROW / 2;
}

function shownOf(lines: Line[]): { shown: Line[]; hidden: number } {
  return lines.length > LIMIT + 1 ? { shown: lines.slice(0, LIMIT), hidden: lines.length - LIMIT } : { shown: lines, hidden: 0 };
}

interface SideProps {
  side: "left" | "right";
  lines: Line[];
  rows: number;
}

function Names({ side, lines, rows, known, onSelect }: SideProps & { known: Set<string>; onSelect: (s: string) => void }) {
  const { shown, hidden } = shownOf(lines);
  const count = shown.length + (hidden ? 1 : 0);
  const top = (i: number) => ({ top: place(i, count, rows) });
  return (
    <ul className={`names ${side}`} aria-label={side === "left" ? "Called by" : "Calls"}>
      {shown.map((l, i) => (
        <li key={l.name} style={top(i)}>
          {known.has(l.other) ? (
            <button type="button" onClick={() => onSelect(l.other)} title={`Show the evidence against ${l.other}`}>
              {l.other}
            </button>
          ) : (
            <span title={l.other}>{l.other}</span>
          )}
          {l.change && <span className="sr-only">, {l.change}</span>}
        </li>
      ))}
      {hidden > 0 && (
        <li style={top(LIMIT)} className="more">
          and {hidden} more
        </li>
      )}
    </ul>
  );
}

function Lines({ side, lines, height, rows }: SideProps & { height: number }) {
  const { shown, hidden } = shownOf(lines);
  const count = shown.length + (hidden ? 1 : 0);
  return (
    <div className="lines" aria-hidden="true">
      <svg viewBox={`0 0 100 ${height}`} preserveAspectRatio="none">
        {[...shown]
          .map((l, i) => ({ l, y: place(i, count, rows) }))
          .reverse() // affected ones last, so that they are on top
          .map(({ l, y }) => {
            const [from, to] = side === "left" ? [y, height / 2] : [height / 2, y];
            return (
              <path
                key={l.name}
                className={l.change ? "affected" : ""}
                d={`M0 ${from} C55 ${from} 45 ${to} 100 ${to}`}
                vectorEffect="non-scaling-stroke"
              />
            );
          })}
      </svg>
      {shown.map((l, i) =>
        l.change ? (
          <span key={l.name} className={side} style={{ top: place(i, count, rows), maxWidth: LABEL }}>
            {l.change}
          </span>
        ) : null,
      )}
    </div>
  );
}
