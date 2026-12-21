import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router";
import {
  ArrowLeft,
  CalendarDays,
  CheckCircle2,
  CircleCheck,
  Download,
  LoaderCircle,
  Pencil,
  Printer,
  TriangleAlert,
  UserCheck,
} from "lucide-react";

import { Page, Panel } from "@/components/layout/page.jsx";
import { EmptyState, PageLoading, QueryError } from "@/components/feedback/data-states.jsx";
import { FailureList } from "@/components/feedback/mutation.jsx";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert.jsx";
import { Badge } from "@/components/ui/badge.jsx";
import { Button } from "@/components/ui/button.jsx";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog.jsx";
import { Label } from "@/components/ui/label.jsx";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select.jsx";
import { useApi } from "@/hooks/use-api.js";
import { ApiError } from "@/services/api/client.js";
import { useAuth } from "@/hooks/use-auth.js";
import { useMutation } from "@/hooks/use-mutation.js";
import { useToast } from "@/hooks/use-toast.js";
import { getFailures, safeMessage } from "@/lib/failures.js";
import { emitOnSuccess, GENERATION_DOMAINS } from "@/lib/propagation.js";
import { downloadExport, getScheduleStatus, getTimetableHome, getTimetableView, runScheduler } from "@/services/api/timetable.js";
import { GenerationProgress } from "@/components/timetable/GenerationProgress.jsx";
import { TimetableGrid, packLanes } from "@/components/timetable/TimetableGrid.jsx";
import { TimetableLegend } from "@/components/timetable/TimetableLegend.jsx";
import { filterDayRows, summarizeDayRows, todayAbbrev } from "@/components/timetable/timetable-helpers.js";

const VALID_VIEWS = ["section", "faculty", "room"];

const VIEW_LABELS = { section: "Section", faculty: "Faculty", room: "Room" };

/** True when at least one scheduled block exists anywhere in the rows. */
function hasScheduledClasses(dayRows) {
  return (dayRows ?? []).some((row) =>
    (row.lanes ?? []).some((lane) => (lane ?? []).some((cell) => !cell.empty))
  );
}

/**
 * Schedule generation panel. Invokes the OR-Tools scheduler via
 * POST /api/schedule/run. Generation REPLACES the stored timetable, so
 * confirmation is required.
 *
 * Concurrency handling:
 * - A run already in progress (another admin, another tab, or this tab
 *   after a reload) is detected via /api/schedule/status on mount and
 *   shown as a live loader; the button stays disabled until it finishes.
 * - A 409 SOLVER_BUSY response switches to watching that run.
 * - If the connection drops or a proxy times out mid-run, the server keeps
 *   solving, so we poll the status for the real outcome instead of
 *   reporting a false failure.
 */
// Polling is gentle on purpose: on a small server every status request
// takes CPU away from the generator. Starts at 3 s, backs off to 15 s.
const WATCH_INTERVAL_MS = 3000;
const WATCH_MAX_INTERVAL_MS = 15000;

function parseServerTime(value) {
  const t = value ? Date.parse(value) : NaN;
  return Number.isFinite(t) ? Math.min(t, Date.now()) : Date.now();
}

function GeneratePanel({ onGenerated }) {
  const toast = useToast();
  const { canEdit: isAdmin } = useAuth();
  const { execute, isSubmitting } = useMutation(runScheduler);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [result, setResult] = useState(null);
  const [startedAt, setStartedAt] = useState(null);
  // Run being watched (started elsewhere, or ours after a dropped connection).
  const [watching, setWatching] = useState(null); // { runId, startedAt, mine }

  const finishWatching = useCallback(
    (run, mine) => {
      setWatching(null);
      const stored = run?.result && typeof run.result === "object" ? run.result : null;
      if (run?.status === "completed") {
        const data = {
          ...(stored || {}),
          message: stored?.message || "Timetable generated.",
          status: stored?.status || "COMPLETED",
          placements: stored?.placements,
        };
        setResult({ ok: true, data });
        if (mine) {
          if (data.partial) toast.warning(data.message, { title: "Timetable generated (partly)" });
          else toast.success(data.message, { title: "Schedule generated" });
        }
        onGenerated();
        emitOnSuccess({ ok: true, data }, GENERATION_DOMAINS);
      } else if (run?.status === "failed") {
        // Rebuild an ApiError-shaped error so FailureList can show the
        // structured problems (rooms/teachers/sections) from the server.
        const error = new ApiError(
          (stored && typeof stored.error === "string" && stored.error) ||
            run.error_message ||
            "Scheduling failed.",
          { status: 422, payload: stored }
        );
        setResult({ ok: false, error });
        if (mine) toast.error(safeMessage(error.message, "Scheduling failed."), { title: "Scheduling failed" });
      }
    },
    [onGenerated, toast]
  );

  // Detect a run that is already in progress when the panel mounts.
  useEffect(() => {
    let cancelled = false;
    getScheduleStatus()
      .then((status) => {
        if (cancelled || !status?.active || !status.run) return;
        setWatching({ runId: status.run.id, startedAt: parseServerTime(status.run.started_at), mine: false });
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  // Poll while watching a run we did not get a direct response for.
  useEffect(() => {
    if (!watching) return undefined;
    let cancelled = false;
    let timer = null;
    let misses = 0;
    async function tick() {
      try {
        const status = await getScheduleStatus();
        if (cancelled) return;
        misses = 0;
        const run = status?.run;
        const sameRun = !watching.runId || run?.id === watching.runId || (run && run.id > watching.runId);
        if (!status?.active && sameRun) {
          finishWatching(run, watching.mine);
          return;
        }
      } catch {
        misses += 1;
        if (misses >= 15) {
          // ~30s of failures: stop polling, let the user retry manually.
          if (!cancelled) {
            setWatching(null);
            setResult({ ok: false, error: new Error("Lost contact with the server. Reload to see the latest timetable.") });
          }
          return;
        }
      }
      if (!cancelled) {
        delay = Math.min(WATCH_MAX_INTERVAL_MS, Math.round(delay * 1.5));
        timer = setTimeout(tick, delay);
      }
    }
    let delay = WATCH_INTERVAL_MS;
    timer = setTimeout(tick, delay);
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [watching, finishWatching]);

  const busy = isSubmitting || watching !== null;

  // Leaving the page doesn't cancel the server run, but warn anyway so the
  // admin doesn't think the result was lost.
  useEffect(() => {
    if (!isSubmitting) return undefined;
    const handler = (event) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [isSubmitting]);

  async function handleConfirm() {
    setConfirmOpen(false);
    if (busy) return; // double-submit guard
    setResult(null);
    const begin = Date.now();
    setStartedAt(begin);
    const res = await execute();
    if (res.ok && res.data?.async) {
      // Background run: the server keeps solving; follow it via polling.
      setWatching({ runId: res.data.run_id ?? null, startedAt: begin, mine: true, expected: res.data.time_limit_seconds });
      return;
    }
    if (res.ok) {
      setResult({ ok: true, data: res.data });
      toast.success(res.data.message || "Timetable generated.", { title: "Schedule generated" });
      onGenerated();
      // Phase 6P: generation replaced the persisted schedule (non-locked rows
      // + specialization slots); every schedule-dependent domain emits.
      emitOnSuccess(res, GENERATION_DOMAINS);
      return;
    }
    const err = res.error;
    if (err?.code === "SOLVER_BUSY") {
      const runId = err?.payload?.details?.solver_run_id ?? null;
      toast.info("Another generation is already running — showing its progress.");
      setWatching({ runId, startedAt: begin, mine: false });
      return;
    }
    if (err && (err.status === 0 || err.status === 502 || err.status === 503 || err.status === 504)) {
      // The request died in transit; the server-side run may still finish.
      setWatching({ runId: null, startedAt: begin, mine: true });
      return;
    }
    // Backend message preserved verbatim (e.g. "Scheduling failed: …");
    // the previous schedule is left untouched server-side.
    setResult({ ok: false, error: err });
    toast.error(safeMessage(err?.message, "Scheduling failed."), { title: "Scheduling failed" });
  }

  return (
    <Panel
      accent="brass"
      title="Generate the timetable"
      description="Runs the scheduler against everything currently entered. On the free server this takes about 3–5 minutes; you can keep working meanwhile."
      actions={
        <Button
          onClick={() => setConfirmOpen(true)}
          disabled={busy || !isAdmin}
          title={!isAdmin ? "Admin or coordinator role required to generate timetable" : undefined}
          size="lg"
        >
          {busy ? (
            <>
              <LoaderCircle className="animate-spin" aria-hidden="true" />
              Generating…
            </>
          ) : (
            "Generate Timetable"
          )}
        </Button>
      }
    >
      {isSubmitting && !watching && startedAt ? (
        <GenerationProgress startedAt={startedAt} />
      ) : null}
      {watching ? (
        <GenerationProgress
          startedAt={watching.startedAt}
          expectedSeconds={watching.expected ? Math.max(8, watching.expected / 2) : 14}
          title={watching.mine ? "Generating timetable" : "Another generation is in progress"}
          note={
            watching.mine
              ? "Large timetables can take a minute or two. You can leave this page — the current timetable stays in place until the new one is saved."
              : "Started by another administrator or tab. The button unlocks automatically when it finishes."
          }
        />
      ) : null}
      {result?.ok && !result.data?.partial ? (
        <Alert variant="success">
          <CircleCheck aria-hidden="true" />
          <AlertTitle>Schedule generated</AlertTitle>
          <AlertDescription>
            <p>{result.data.message}</p>
            <p className="mt-1 text-xs tabular-nums">
              Status: {result.data.status} · {result.data.placements} class blocks placed
            </p>
          </AlertDescription>
        </Alert>
      ) : null}
      {result?.ok && result.data?.partial ? (
        <div className="space-y-3">
          <Alert variant="warning">
            <TriangleAlert aria-hidden="true" />
            <AlertTitle>Timetable generated — some classes didn't fit</AlertTitle>
            <AlertDescription>
              <p>{safeMessage(result.data.message, "")}</p>
              {result.data.total_periods ? (
                <div className="mt-2">
                  <div className="h-2 w-full max-w-md overflow-hidden rounded-full bg-amber-100" aria-hidden="true">
                    <div
                      className="h-full rounded-full bg-amber-500"
                      style={{ width: `${Math.round((100 * result.data.placed_periods) / result.data.total_periods)}%` }}
                    />
                  </div>
                  <p className="mt-1 text-xs tabular-nums">
                    {Math.round((100 * result.data.placed_periods) / result.data.total_periods)}% of teaching hours placed
                  </p>
                </div>
              ) : null}
            </AlertDescription>
          </Alert>
          {Array.isArray(result.data.failures) && result.data.failures.length > 0 ? (
            <FailureList failures={result.data.failures} title="What couldn't be scheduled, and why" />
          ) : null}
        </div>
      ) : null}
      {result && !result.ok ? (
        <Alert variant="destructive">
          <TriangleAlert aria-hidden="true" />
          <AlertTitle>Scheduling failed</AlertTitle>
          <AlertDescription>
            {safeMessage(result.error.message, "The scheduler could not produce a timetable.")}
          </AlertDescription>
        </Alert>
      ) : null}
      {result && !result.ok && getFailures(result.error).length > 0 ? (
        <div className="mt-3">
          <FailureList failures={getFailures(result.error)} title="Why scheduling failed" />
        </div>
      ) : null}

      <Dialog open={confirmOpen} onOpenChange={setConfirmOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Generate timetable?</DialogTitle>
            <DialogDescription>
              Runs the scheduler against everything currently entered. This replaces the current
              timetable. On the free server this takes about 3–5 minutes; you can keep working meanwhile.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirmOpen(false)}>
              Cancel
            </Button>
            <Button onClick={handleConfirm}>Generate</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Panel>
  );
}

export function TimetablePage() {
  const { data, error, isLoading, retry } = useApi(getTimetableHome, ["schedule"]);

  if (isLoading && !data) {
    return (
      <Page title="Timetable" subtitle="Generate the schedule, then look it up by section, faculty member, or room.">
        <PageLoading rows={6} label="Loading timetable…" />
      </Page>
    );
  }

  if (error && !data) {
    return (
      <Page title="Timetable" subtitle="Generate the schedule, then look it up by section, faculty member, or room.">
        <QueryError error={error} onRetry={retry} />
      </Page>
    );
  }

  const sections = data.sections ?? [];
  const faculty = data.faculty ?? [];
  const rooms = data.rooms ?? [];

  return (
    <Page title="Timetable" subtitle="Generate the schedule, then look it up by section, faculty member, or room.">
      <div className="space-y-5">
        <GeneratePanel onGenerated={retry} />
        {data.has_schedule ? (
          <p className="flex items-center gap-2 text-sm font-medium text-sage">
            <CheckCircle2 className="size-4" aria-hidden="true" />
            A timetable has been generated — pick a view below.
          </p>
        ) : (
          <p className="text-sm text-muted-foreground">
            No timetable has been generated yet — use Generate above, then pick a view below.
          </p>
        )}

        <div className="grid max-w-[1060px] gap-3 md:grid-cols-2">
          <Link
            to="/timetable/editor"
            className="flex items-center gap-3 rounded-lg border border-line bg-panel p-4 outline-none transition-colors hover:border-steel focus-visible:ring-2 focus-visible:ring-ring"
          >
            <Pencil className="size-6 shrink-0 text-[#0F172A]" aria-hidden="true" />
            <span>
              <span className="block text-sm font-semibold text-ink">Edit the timetable</span>
              <span className="block text-sm text-muted-foreground">
                Move classes with backend validation — the timetable is never regenerated here.
              </span>
            </span>
          </Link>
          <Link
            to="/timetable/free"
            className="flex items-center gap-3 rounded-lg border border-line bg-panel p-4 outline-none transition-colors hover:border-steel focus-visible:ring-2 focus-visible:ring-ring"
          >
            <UserCheck className="size-6 shrink-0 text-sage" aria-hidden="true" />
            <span>
              <span className="block text-sm font-semibold text-ink">Who&apos;s free when</span>
              <span className="block text-sm text-muted-foreground">
                See every faculty member&apos;s status hour-by-hour for a chosen day.
              </span>
            </span>
          </Link>
        </div>

        <div className="grid gap-5 lg:grid-cols-3">
          <Panel accent="steel" title="By Section">
            {sections.length === 0 ? (
              <p className="text-sm text-muted-foreground">No sections yet.</p>
            ) : (
              <div className="flex flex-wrap gap-2">
                {sections.map((section) => (
                  <Button key={section.id} asChild variant="outline" size="sm">
                    <Link to={`/timetable/section/${section.id}`}>{section.name}</Link>
                  </Button>
                ))}
              </div>
            )}
          </Panel>
          <Panel accent="steel" title="By Faculty">
            {faculty.length === 0 ? (
              <p className="text-sm text-muted-foreground">No faculty yet.</p>
            ) : (
              <div className="flex flex-wrap gap-2">
                {faculty.map((member) => (
                  <Button key={member.id} asChild variant="outline" size="sm">
                    <Link to={`/timetable/faculty/${member.id}`}>{member.name}</Link>
                  </Button>
                ))}
              </div>
            )}
          </Panel>
          <Panel accent="steel" title="By Room">
            {rooms.length === 0 ? (
              <p className="text-sm text-muted-foreground">No rooms yet.</p>
            ) : (
              <div className="flex flex-wrap gap-2">
                {rooms.map((room) => (
                  <Button key={room.id} asChild variant="outline" size="sm">
                    <Link to={`/timetable/room/${room.id}`}>Room {room.name}</Link>
                  </Button>
                ))}
              </div>
            )}
          </Panel>
        </div>
      </div>
    </Page>
  );
}

export function TimetableViewPage() {
  const { view, id } = useParams();
  const isValidView = VALID_VIEWS.includes(view);
  const fetcher = useCallback(() => getTimetableView(view, id), [view, id]);
  const { data, error, isLoading, retry } = useApi(fetcher, ["schedule"]);
  const toast = useToast();
  const [exporting, setExporting] = useState(null);
  async function handleExport(fmt) {
    setExporting(fmt);
    try {
      await downloadExport(view, id, fmt);
    } catch (err) {
      toast.error(safeMessage(err?.message, "Export failed."), { title: "Export failed" });
    } finally {
      setExporting(null);
    }
  }
  // Phase 6R: display-only day filter + informational today marker.
  // Both derive from the already-fetched payload: no extra GET, no
  // invalidation, no mutation. `today` is computed once (no timer).
  const [dayFilter, setDayFilter] = useState("all");
  const today = useMemo(() => todayAbbrev(), []);
  // A new view/id reuses this component: reset the display filter so a
  // previous day choice never masquerades as missing data. Render-time
  // state adjustment (the sanctioned alternative to a reset effect) —
  // local state only, no GET, no invalidation.
  const [filterScope, setFilterScope] = useState(null);
  const scope = `${view}/${id}`;
  if (filterScope !== scope) {
    setFilterScope(scope);
    setDayFilter("all");
  }

  if (!isValidView) {
    return (
      <Page
        title="Timetable"
        subtitle="Day × period grid for one section, faculty member, or room."
        breadcrumbs={[{ label: "Timetable", to: "/timetable" }, { label: "Not found" }]}
      >
        <QueryError
          error={{ message: `Invalid view "${view}". Use 'section', 'faculty', or 'room'.`, status: 404 }}
        />
      </Page>
    );
  }

  if (isLoading && !data) {
    return (
      <Page
        title="Timetable"
        subtitle="Day × period grid for one section, faculty member, or room."
        breadcrumbs={[{ label: "Timetable", to: "/timetable" }, { label: "Loading…" }]}
      >
        <PageLoading rows={8} label="Loading timetable…" />
      </Page>
    );
  }

  if (error && !data) {
    return (
      <Page
        title="Timetable"
        subtitle="Day × period grid for one section, faculty member, or room."
        breadcrumbs={[{ label: "Timetable", to: "/timetable" }, { label: "Error" }]}
      >
        <QueryError error={error} onRetry={retry} />
      </Page>
    );
  }

  const periods = data.periods ?? [];
  const dayRows = data.day_rows ?? [];
  const days = data.days ?? dayRows.map((row) => row.day);
  // Distinguish "no timetable exists" from "timetable exists but this
  // day filter matches nothing": the filter only hides rows locally.
  const hasAny = hasScheduledClasses(dayRows);
  // Plain calls (not hooks): this block runs after the loading/error
  // early returns above, so hooks would be conditional here. The dataset
  // is one view's grid — recomputation per render is negligible.
  const visibleRows = filterDayRows(dayRows, dayFilter);
  const summary = summarizeDayRows(dayRows);
  const multiLaneDays = visibleRows
    .filter((row) => packLanes(row.lanes, periods.length).laneCount > 1)
    .map((row) => row.day);
  const filteredEmpty = !hasScheduledClasses(visibleRows);
  const todayShown = today != null && days.includes(today);

  const contextBits = [
    `${days.length} ${days.length === 1 ? "day" : "days"} × ${periods.length} ${periods.length === 1 ? "period" : "periods"}`,
    `${summary.total} ${summary.total === 1 ? "class" : "classes"}`,
  ];
  if (summary.multi > 0) {
    contextBits.push(`${summary.multi} multi-period`);
  }
  if (summary.fixed > 0) {
    contextBits.push(`${summary.fixed} fixed`);
  }
  if (summary.spec > 0) {
    contextBits.push(`${summary.spec} specialization`);
  }

  return (
    <Page
      title={data.title}
      subtitle={data.extra || "Day × period grid for one section, faculty member, or room."}
      breadcrumbs={[{ label: "Timetable", to: "/timetable" }, { label: data.title }]}
      actions={
        <>
          <Button asChild variant="outline" size="sm">
            <Link to="/timetable/editor">
              <Pencil aria-hidden="true" />
              Open in Editor
            </Link>
          </Button>
          <Button variant="outline" size="sm" disabled={exporting !== null} onClick={() => handleExport("xlsx")}>
            <Download aria-hidden="true" />
            {exporting === "xlsx" ? "Preparing…" : "Excel"}
          </Button>
          <Button variant="outline" size="sm" disabled={exporting !== null} onClick={() => handleExport("csv")}>
            <Download aria-hidden="true" />
            {exporting === "csv" ? "Preparing…" : "CSV"}
          </Button>
          <Button variant="outline" size="sm" disabled={exporting !== null} onClick={() => handleExport("html")}>
            <Printer aria-hidden="true" />
            {exporting === "html" ? "Preparing…" : "Print"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-2" aria-label="Timetable context">
          <Badge variant="secondary">{VIEW_LABELS[view] ?? view} view</Badge>
          <span className="text-xs text-muted-foreground" role="status">
            {contextBits.join(" · ")}
            {todayShown ? ` · Today: ${today}` : null}
          </span>
        </div>
        <TimetableLegend />
        {days.length > 1 ? (
          <div className="flex flex-wrap items-end gap-3">
            <div>
              <Label htmlFor="timetable-day-filter">Day</Label>
              <Select value={dayFilter} onValueChange={setDayFilter}>
                <SelectTrigger id="timetable-day-filter" className="mt-1.5 w-[180px]">
                  <SelectValue placeholder="All days" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">All days</SelectItem>
                  {days.map((day) => (
                    <SelectItem key={day} value={day}>
                      {day}
                      {day === today ? " (today)" : ""}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <p className="pb-2 text-xs text-muted-foreground">
              Display only — filtering never changes the timetable.
            </p>
          </div>
        ) : null}
        {!hasAny ? (
          <EmptyState
            icon={CalendarDays}
            title="No scheduled classes yet"
            description="Nothing is placed for this view. Generate the timetable first, or check that sections, assignments, and configuration are in place."
            action={
              <div className="mt-2 flex flex-wrap justify-center gap-2">
                <Button asChild>
                  <Link to="/timetable">Go to timetable generation</Link>
                </Button>
                <Button asChild variant="outline">
                  <Link to="/assignments">Review teaching assignments</Link>
                </Button>
              </div>
            }
          />
        ) : filteredEmpty ? (
          <EmptyState
            icon={CalendarDays}
            title={`No classes on ${dayFilter}`}
            description="This timetable exists — the selected day just has nothing scheduled for this view."
            action={
              <Button variant="outline" className="mt-2" onClick={() => setDayFilter("all")}>
                Show all days
              </Button>
            }
          />
        ) : (
          <>
            <h2 id="timetable-grid-heading" className="sr-only">
              {data.title} grid
            </h2>
            <TimetableGrid
              periods={periods}
              dayRows={visibleRows}
              labelledBy="timetable-grid-heading"
              today={today}
            />
            {multiLaneDays.length > 0 ? (
              <p className="text-xs text-muted-foreground">
                Classes in the same cell run at the same time for different students (G1/G2 lab groups or
                different electives) in different rooms — not a conflict.
              </p>
            ) : null}
          </>
        )}
        <div>
          <Button asChild variant="outline" size="sm">
            <Link to="/timetable">
              <ArrowLeft aria-hidden="true" />
              Back
            </Link>
          </Button>
        </div>
      </div>
    </Page>
  );
}
