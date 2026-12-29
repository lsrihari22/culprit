import type { Evidence, Kind } from "./data";

export const clock = (seconds: number) =>
  new Date(seconds * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

export const day = (seconds: number) =>
  new Date(seconds * 1000).toLocaleDateString([], { day: "numeric", month: "short" });

/** 90 becomes "1 min 30 s". */
export function duration(seconds: number): string {
  const total = Math.round(Math.abs(seconds));
  if (total < 60) return `${total} s`;
  if (total < 3600) return total % 60 ? `${Math.floor(total / 60)} min ${total % 60} s` : `${total / 60} min`;
  const minutes = Math.round((total % 3600) / 60);
  return minutes ? `${Math.floor(total / 3600)} h ${minutes} min` : `${Math.floor(total / 3600)} h`;
}

/** Time in a chart, seen from the start of the incident. */
export function offset(seconds: number): string {
  if (seconds === 0) return "start";
  const minutes = Math.floor(Math.abs(seconds) / 60);
  const rest = String(Math.abs(seconds) % 60).padStart(2, "0");
  return `${seconds < 0 ? "−" : "+"}${minutes}:${rest}`;
}

const compact = new Intl.NumberFormat("en", { maximumSignificantDigits: 3, notation: "compact" });

export function milliseconds(value: number): string {
  return Math.abs(value) >= 1000 ? `${compact.format(value / 1000)} s` : `${compact.format(value)} ms`;
}

export function percent(value: number): string {
  return `${compact.format(value * 100)}%`;
}

interface Scale {
  /** What the numbers on the axis mean. */
  title: string;
  factor: number;
  show: (value: number) => string;
}

/** Metrics have different units in every setup, so they are shown as a multiple of their normal level. */
export function scaleFor(evidence: Evidence): Scale {
  const perMinute = { factor: 6, show: (v: number) => compact.format(v) };
  const byKind: Record<Kind, Scale> = {
    delay: { title: "Extra time per call", factor: 1, show: milliseconds },
    errors: { title: "Share of calls that failed", factor: 1, show: percent },
    logs: { title: "Error lines per minute", ...perMinute },
    metric:
      evidence.before > 0
        ? { title: "Compared with normal", factor: 1 / evidence.before, show: (v) => `${compact.format(v)}x` }
        : { title: "Level", factor: 1, show: (v) => compact.format(v) },
  };
  if (evidence.kind === "metric" && evidence.signal.endsWith("_error")) {
    return { title: "Errors per minute", ...perMinute };
  }
  return byKind[evidence.kind];
}

/** Round axis values that end at or just above the largest value. */
export function ticks(max: number, count = 2): number[] {
  if (max <= 0) return [0, 1];
  const rough = max / count;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= rough - 1e-12) ?? rough;
  return Array.from({ length: count + 1 }, (_, i) => i * step);
}
