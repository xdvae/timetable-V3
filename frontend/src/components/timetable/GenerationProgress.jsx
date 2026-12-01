import { useEffect, useState } from "react";
import { Check, LoaderCircle } from "lucide-react";

import { cn } from "@/lib/utils";

/**
 * Solver stages. The backend runs one synchronous CP-SAT solve and exposes
 * no progress events, so stages advance on elapsed time calibrated to real
 * runs (first full timetable ≈ 5–10s, then optimisation until it stalls).
 * The bar eases toward — but never reaches — 100% until the server answers,
 * so it can never claim "done" before the timetable is actually saved.
 */
const STAGES = [
  { at: 0, label: "Loading rooms, faculty and workload" },
  { at: 1.5, label: "Building constraints" },
  { at: 4, label: "Searching for a clash-free timetable" },
  { at: 12, label: "Optimising compactness & preferences" },
  { at: 26, label: "Finalising and saving" },
];

function stageIndex(elapsed) {
  let idx = 0;
  STAGES.forEach((stage, i) => {
    if (elapsed >= stage.at) idx = i;
  });
  return idx;
}

function progressFor(elapsed, expected) {
  // Ease-out curve: ~63% at `expected`, asymptotic to 96%.
  return Math.min(96, 96 * (1 - Math.exp(-elapsed / Math.max(1, expected))));
}

function formatElapsed(seconds) {
  const s = Math.floor(seconds);
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}

/**
 * @param {{ startedAt: number, expectedSeconds?: number, title?: string, note?: string }} props
 *   startedAt — epoch ms when the run began (server time for runs started elsewhere).
 */
export function GenerationProgress({ startedAt, expectedSeconds = 14, title = "Generating timetable", note }) {
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 250);
    return () => clearInterval(id);
  }, []);

  const elapsed = Math.max(0, (now - startedAt) / 1000);
  const current = stageIndex(elapsed);
  const pct = progressFor(elapsed, expectedSeconds);

  return (
    <div
      className="rounded-lg border border-slate-200 bg-gradient-to-br from-slate-50 to-white p-4 shadow-sm"
      role="status"
      aria-live="polite"
      aria-busy="true"
    >
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <span className="relative flex size-8 items-center justify-center rounded-full bg-slate-900 text-white">
            <LoaderCircle className="size-4 animate-spin" aria-hidden="true" />
            <span className="absolute inset-0 animate-ping rounded-full bg-slate-900/20" aria-hidden="true" />
          </span>
          <div>
            <p className="text-sm font-semibold text-slate-900">{title}</p>
            <p className="text-xs text-slate-500">{STAGES[current].label}…</p>
          </div>
        </div>
        <span className="font-mono text-xs tabular-nums text-slate-500" aria-label="Elapsed time">
          {formatElapsed(elapsed)}
        </span>
      </div>

      <div
        className="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-slate-200"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(pct)}
        aria-label="Generation progress"
      >
        <div
          className="relative h-full rounded-full bg-slate-900 transition-[width] duration-300 ease-out"
          style={{ width: `${pct}%` }}
        >
          <span className="absolute inset-0 animate-pulse bg-white/20" aria-hidden="true" />
        </div>
      </div>

      <ol className="mt-3 grid gap-1.5 sm:grid-cols-5">
        {STAGES.map((stage, i) => {
          const done = i < current;
          const active = i === current;
          return (
            <li
              key={stage.label}
              className={cn(
                "flex items-start gap-1.5 text-[11px] leading-snug transition-colors",
                done ? "text-slate-700" : active ? "font-medium text-slate-900" : "text-slate-400"
              )}
            >
              <span
                className={cn(
                  "mt-0.5 flex size-3.5 shrink-0 items-center justify-center rounded-full border",
                  done
                    ? "border-emerald-600 bg-emerald-600 text-white"
                    : active
                      ? "border-slate-900"
                      : "border-slate-300"
                )}
                aria-hidden="true"
              >
                {done ? <Check className="size-2.5" strokeWidth={3} /> : null}
                {active ? <span className="size-1.5 animate-pulse rounded-full bg-slate-900" /> : null}
              </span>
              {stage.label}
            </li>
          );
        })}
      </ol>

      <p className="mt-3 text-xs text-slate-500">
        {note ||
          "You can keep using other pages — the current timetable stays in place until the new one is saved."}
      </p>
    </div>
  );
}
