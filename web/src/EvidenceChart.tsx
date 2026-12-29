import { useEffect, useRef, useState } from "react";
import type { KeyboardEvent, PointerEvent } from "react";
import type { Evidence, Point } from "./data";
import { offset, scaleFor, ticks } from "./format";

const HEIGHT = 116;
const LEFT = 48;
const RIGHT = 8;
const TOP = 8;
const BOTTOM = 20;

interface Props {
  evidence: Evidence;
  startedAt: number;
  number: number;
}

/** One signal over time. Grey is normal, red is since the incident began. */
export function EvidenceChart({ evidence, startedAt, number }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(560);
  const [active, setActive] = useState<number | null>(null);

  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => entry && setWidth(entry.contentRect.width));
    observer.observe(box.current!);
    return () => observer.disconnect();
  }, []);

  const scale = scaleFor(evidence);
  const points = evidence.points.map(([t, v]): Point => [t - startedAt, v === null ? null : v * scale.factor]);
  const first = points[0]?.[0] ?? 0;
  const last = points.at(-1)?.[0] ?? 1;
  const levels = ticks(Math.max(...points.map((p) => p[1] ?? 0)));
  const x = (t: number) => LEFT + ((t - first) / (last - first || 1)) * (width - LEFT - RIGHT);
  const y = (v: number) => TOP + (1 - v / levels.at(-1)!) * (HEIGHT - TOP - BOTTOM);
  const start = points.findIndex((p) => p[0] >= 0);
  const current = active === null ? undefined : points[active];

  const onMove = (event: PointerEvent<SVGSVGElement>) => {
    const position = event.clientX - event.currentTarget.getBoundingClientRect().left;
    const share = (position - LEFT) / (width - LEFT - RIGHT);
    setActive(Math.min(Math.max(Math.round(share * (points.length - 1)), 0), points.length - 1));
  };
  const onKey = (event: KeyboardEvent) => {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!step) return;
    event.preventDefault();
    setActive((now) => Math.min(Math.max((now ?? start) + step, 0), points.length - 1));
  };

  return (
    <figure>
      <figcaption>
        <b>{evidence.text}</b>
        <span>{scale.title}</span>
      </figcaption>
      <div className="chart" ref={box}>
        <svg
          width={width}
          height={HEIGHT}
          role="img"
          tabIndex={0}
          aria-label={`${scale.title}, ten seconds per point. ${evidence.text}. Use the arrow keys to read values.`}
          onPointerMove={onMove}
          onPointerLeave={() => setActive(null)}
          onFocus={() => setActive(start)}
          onBlur={() => setActive(null)}
          onKeyDown={onKey}
        >
          {levels.map((level) => (
            <g key={level}>
              <line className={level ? "grid" : "axis"} x1={LEFT} x2={width - RIGHT} y1={y(level)} y2={y(level)} />
              <text x={LEFT - 8} y={y(level)} dy="0.32em" textAnchor="end">
                {scale.show(level)}
              </text>
            </g>
          ))}
          <line className="start" x1={x(0)} x2={x(0)} y1={TOP} y2={HEIGHT - BOTTOM} />
          <text x={x(first)} y={HEIGHT - 5}>
            {offset(first)}
          </text>
          <text x={x(0)} y={HEIGHT - 5} textAnchor="middle">
            start
          </text>
          {last > 60 && (
            <text x={x(last)} y={HEIGHT - 5} textAnchor="end">
              {offset(last)}
            </text>
          )}
          <path className="before" d={path(points.slice(0, start + 1), x, y)} />
          <path className="after" d={path(points.slice(start), x, y)} />
          {gaps(points).map(([from, to]) => (
            <text key={from} className="gap" x={(x(from) + x(to)) / 2} y={y(0) - 8}>
              no data
            </text>
          ))}
          {current && (
            <g className="cursor">
              <line x1={x(current[0])} x2={x(current[0])} y1={TOP} y2={HEIGHT - BOTTOM} />
              {current[1] !== null && <circle cx={x(current[0])} cy={y(current[1])} r={4.5} />}
            </g>
          )}
        </svg>
        {current && (
          <output
            className={x(current[0]) > width / 2 ? "tip left" : "tip"}
            style={{ left: x(current[0]) }}
            aria-label={`Evidence ${number}`}
          >
            <b>{current[1] === null ? "no data" : scale.show(current[1])}</b> {offset(current[0])}
          </output>
        )}
      </div>
      <details>
        <summary>Show the numbers</summary>
        <div className="numbers" tabIndex={0} role="region" aria-label={`Numbers for evidence ${number}`}>
          <table>
            <thead>
              <tr>
                <th scope="col">Time</th>
                <th scope="col">{scale.title}</th>
              </tr>
            </thead>
            <tbody>
              {points.map(([t, v]) => (
                <tr key={t}>
                  <td>{offset(t)}</td>
                  <td>{v === null ? "no data" : scale.show(v)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}

/** Stretches of at least 90 seconds without data, before and after the start. */
function gaps(points: Point[]): [from: number, to: number][] {
  const found: [number, number][] = [];
  for (const side of [points.filter((p) => p[0] < 0), points.filter((p) => p[0] >= 0)]) {
    let from: number | null = null;
    for (const [i, [t, v]] of side.entries()) {
      if (v === null) from ??= t;
      const ends = from !== null && (v !== null || i === side.length - 1);
      if (from !== null && ends && t - from >= 90) found.push([from, t]);
      if (v !== null) from = null;
    }
  }
  return found;
}

/** An SVG path that is interrupted where there is no data. */
function path(points: Point[], x: (t: number) => number, y: (v: number) => number): string {
  let pen = "M";
  let result = "";
  for (const [t, v] of points) {
    if (v === null) {
      pen = "M";
      continue;
    }
    result += `${pen}${x(t).toFixed(1)} ${y(v).toFixed(1)}`;
    pen = "L";
  }
  return result;
}
