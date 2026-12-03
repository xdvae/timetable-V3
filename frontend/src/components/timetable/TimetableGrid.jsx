import { TimetableClassBlock } from "./TimetableClassBlock.jsx";
import { cn } from "@/lib/utils";

const DAY_COL = "120px";
const PERIOD_MIN = "132px";

/**
 * Day × period grid rendered with native CSS Grid (no calendar library,
 * no colspans, no pixel positioning). The backend already computes lanes:
 * each lane is one grid row for that day, multi-period blocks span columns
 * via `gridColumn`, and parallel sessions stack as separate rows under the
 * same day label — the same semantics as the Jinja timetable.
 *
 * Phase 6R: the pinned day column carries `z-index` so scrolling lane
 * cells can no longer paint over it, and an optional informational
 * `today` abbreviation highlights the current day row (derived from the
 * backend day names — never fabricated; null hides the marker).
 */
export function TimetableGrid({ periods, dayRows, labelledBy, today }) {
  const periodCount = periods.length;
  const columns = `${DAY_COL} repeat(${periodCount}, minmax(${PERIOD_MIN}, 1fr))`;
  const minWidth = `calc(${DAY_COL} + ${periodCount} * ${PERIOD_MIN})`;

  return (
    <div className="overflow-x-auto rounded-lg border border-line" role="grid" aria-labelledby={labelledBy}>
      {/* Period header */}
      <div className="grid gap-px bg-line" style={{ gridTemplateColumns: columns, minWidth }}>
        <div
          role="columnheader"
          className="sticky left-0 z-30 bg-muted px-2 py-2 text-xs font-semibold text-ink"
        >
          Day / Time
        </div>
        {periods.map((period, index) => (
          <div
            key={`${period}-${index}`}
            role="columnheader"
            className="bg-muted px-2 py-2 text-center text-xs font-semibold whitespace-normal text-ink tabular-nums"
          >
            {period}
          </div>
        ))}
      </div>

      {/* One block per day. Classes at the same time and length (e.g. G1
          and G2 in different labs, or parallel electives) share one cell. */}
      {dayRows.map((row) => {
        const isToday = today != null && row.day === today;
        const packed = packLanes(row.lanes, periodCount);
        return (
          <div
            key={row.day}
            role="row"
            className="grid gap-px border-t border-line bg-line"
            style={{ gridTemplateColumns: columns, minWidth }}
            aria-label={isToday ? `${row.day} (today)` : row.day}
          >
            <div
              role="rowheader"
              className={cn(
                "sticky left-0 z-10 flex items-center gap-1.5 bg-steel-tint px-2 py-2 text-sm font-semibold text-ink",
                isToday && "bg-slate-200/70"
              )}
              style={{ gridRow: `1 / span ${packed.laneCount}` }}
            >
              {row.day}
              {isToday ? (
                <span className="rounded bg-[#0F172A] px-1.5 py-0.5 text-[0.65rem] font-semibold text-white">
                  Today
                </span>
              ) : null}
            </div>
            {packed.empties.map(({ col, lane }) => (
              <div
                key={`e-${lane}-${col}`}
                role="gridcell"
                aria-label={`${row.day} period ${col - 1}: no class`}
                className="min-h-[4.5rem] bg-panel"
                style={{ gridColumn: `${col} / span 1`, gridRow: lane + 1 }}
              />
            ))}
            {packed.groups.map((group) => (
              <div
                key={`g-${group.lane}-${group.start}`}
                role="gridcell"
                className="flex min-h-[4.5rem] flex-col gap-1 bg-panel"
                style={{ gridColumn: `${group.start} / span ${group.colspan}`, gridRow: group.lane + 1 }}
              >
                {group.classes.map((classInfo, i) => (
                  <TimetableClassBlock key={classInfo?.id ?? i} classInfo={classInfo} />
                ))}
              </div>
            ))}
          </div>
        );
      })}
    </div>
  );
}

/**
 * Re-pack the server's lanes: classes with the same start and length share
 * one cell; remaining overlaps get as few extra rows as possible.
 */
export function packLanes(lanes, periodCount) {
  const byKey = new Map();
  for (const lane of lanes ?? []) {
    let start = 2;
    for (const cell of lane ?? []) {
      if (!cell.empty && cell.class) {
        const key = `${start}:${cell.colspan}`;
        if (!byKey.has(key)) byKey.set(key, { start, colspan: cell.colspan, classes: [] });
        byKey.get(key).classes.push(cell.class);
      }
      start += cell.colspan;
    }
  }
  const groups = [...byKey.values()].sort((a, b) => a.start - b.start || b.colspan - a.colspan);
  const laneEnds = [];
  for (const g of groups) {
    let lane = laneEnds.findIndex((end) => end <= g.start);
    if (lane === -1) {
      lane = laneEnds.length;
      laneEnds.push(0);
    }
    laneEnds[lane] = g.start + g.colspan;
    g.lane = lane;
  }
  const laneCount = Math.max(1, laneEnds.length);
  const covered = new Set();
  for (const g of groups) for (let c = g.start; c < g.start + g.colspan; c++) covered.add(`${g.lane}:${c}`);
  const empties = [];
  for (let lane = 0; lane < laneCount; lane++)
    for (let col = 2; col < 2 + periodCount; col++) if (!covered.has(`${lane}:${col}`)) empties.push({ col, lane });
  return { groups, empties, laneCount };
}
