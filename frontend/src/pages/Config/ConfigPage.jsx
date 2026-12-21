import { useState } from "react";
import { Plus, Trash2, Wand2 } from "lucide-react";

import { InfoDrawerButton, InfoSpecCard } from "@/components/layout/InfoDrawerButton.jsx";
import { Page, Panel } from "@/components/layout/page.jsx";
import { PageLoading, QueryError } from "@/components/feedback/data-states.jsx";
import { FieldError, MutationFailure } from "@/components/feedback/mutation.jsx";
import { Button } from "@/components/ui/button.jsx";
import { Input } from "@/components/ui/input.jsx";
import { Label } from "@/components/ui/label.jsx";
import { useApi } from "@/hooks/use-api.js";
import { useMutation } from "@/hooks/use-mutation.js";
import { useToast } from "@/hooks/use-toast.js";
import { ALL_DATA_DOMAINS, CONFIG_DOMAINS, emitOnSuccess } from "@/lib/propagation.js";
import { getConfig, resetData, saveConfig } from "@/services/api/config.js";
import { useAuth } from "@/hooks/use-auth.js";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog.jsx";
import { cn } from "@/lib/utils";

function ConfigInfoDrawer() {
  return (
    <InfoDrawerButton
      title="Configuration Guide"
      description="Field formats, capacity auto-splitting, and scheduling constraints."
    >
      <InfoSpecCard title="Capacity & Auto-Splitting" badge="Sections & Labs">
        <ul className="list-disc space-y-1.5 pl-4">
          <li>
            <strong>Max section size:</strong> A section is automatically split into multiple sections once enrollment exceeds this limit.
          </li>
          <li>
            <strong>Max lab group size:</strong> A section is split into smaller lab groups once it exceeds this equipment/seating limit.
          </li>
        </ul>
      </InfoSpecCard>

      <InfoSpecCard title="Days & Periods Format" badge="Schedule Grid">
        <ul className="list-disc space-y-1.5 pl-4">
          <li>
            <strong>Working days:</strong> Tick the days classes can run on.
          </li>
          <li>
            <strong>Periods:</strong> Set each period's start and end time, add or remove rows, or use
            <em> Generate</em> to fill a day of equal-length periods.
          </li>
        </ul>
      </InfoSpecCard>

      <InfoSpecCard title="Scheduling Rules" badge="Solver">
        <ul className="list-disc space-y-1.5 pl-4">
          <li>
            <strong>Lunch where possible:</strong> like flexible lunch, but a few days may go without lunch when
            that's the only way to fit every class.
          </li>
          <li>
            <strong>Flexible lunch:</strong> each teacher and each section keeps at least one free period inside the
            lunch window every day; the scheduler chooses which one.
          </li>
          <li>
            <strong>Fixed lunch:</strong> everyone breaks at the same time and no lab block runs across it.
          </li>
          <li>
            <strong>Back-to-back limit (optional):</strong> requires a free period after a run of classes. There is no
            weekly hours cap.
          </li>
        </ul>
      </InfoSpecCard>
    </InfoDrawerButton>
  );
}

function ConfigField({ id, label, hint, error, children }) {
  return (
    <div>
      <Label htmlFor={id}>{label}</Label>
      <div className="mt-1.5">{children}</div>
      {hint ? <p className="mt-1 text-xs text-slate-500">{hint}</p> : null}
      <FieldError id={`${id}-error`} message={error} />
    </div>
  );
}

const ALL_DAYS = [
  ["Mon", "Monday"],
  ["Tue", "Tuesday"],
  ["Wed", "Wednesday"],
  ["Thu", "Thursday"],
  ["Fri", "Friday"],
  ["Sat", "Saturday"],
  ["Sun", "Sunday"],
];

function toMinutes(hhmm) {
  const m = /^(\d{1,2}):(\d{2})$/.exec(hhmm || "");
  return m ? Number(m[1]) * 60 + Number(m[2]) : null;
}

function fromMinutes(total) {
  const t = ((total % 1440) + 1440) % 1440;
  return `${String(Math.floor(t / 60)).padStart(2, "0")}:${String(t % 60).padStart(2, "0")}`;
}

function parsePeriods(raw) {
  return String(raw || "")
    .split("|")
    .map((p) => p.trim())
    .filter(Boolean)
    .map((p) => {
      const [start = "", end = ""] = p.split("-").map((x) => x.trim());
      return { start, end };
    });
}

function periodLabel(p, i) {
  return p?.start && p?.end ? `${p.start}–${p.end}` : `Period ${i + 1}`;
}

/** Tick-box chip used for days and lunch periods. */
function CheckChip({ checked, onChange, disabled, children, title }) {
  return (
    <label
      title={title}
      className={cn(
        "inline-flex cursor-pointer select-none items-center gap-2 rounded-lg border px-3 py-2 text-sm transition",
        checked
          ? "border-[#0F172A] bg-[#0F172A] text-white shadow-sm"
          : "border-slate-300 bg-white text-slate-700 hover:border-slate-400",
        disabled && "cursor-not-allowed opacity-60"
      )}
    >
      <input
        type="checkbox"
        className="size-4 accent-white"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        disabled={disabled}
      />
      {children}
    </label>
  );
}

function RadioCard({ name, value, checked, onChange, title, description, disabled, children }) {
  return (
    <label
      className={cn(
        "block cursor-pointer rounded-lg border p-3.5 transition",
        checked ? "border-[#0F172A] bg-slate-50 ring-1 ring-[#0F172A]" : "border-slate-200 hover:border-slate-300",
        disabled && "cursor-not-allowed opacity-60"
      )}
    >
      <span className="flex items-start gap-3">
        <input
          type="radio"
          name={name}
          value={value}
          checked={checked}
          onChange={() => onChange(value)}
          disabled={disabled}
          className="mt-0.5 size-4 accent-[#0F172A]"
        />
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-medium text-slate-900">{title}</span>
          <span className="mt-0.5 block text-xs text-slate-500">{description}</span>
          {checked && children ? <span className="mt-3 block">{children}</span> : null}
        </span>
      </span>
    </label>
  );
}

/**
 * Editable scheduling configuration. All fields mirror the backend config
 * contract; validation stays server-side and field errors map back onto inputs.
 */
function ConfigForm({ initial, onSaved }) {
  const toast = useToast();
  const { execute, isSubmitting, error, fieldErrors } = useMutation(saveConfig);
  const [sessionName, setSessionName] = useState(initial.session_name ?? "");
  const [maxSectionSize, setMaxSectionSize] = useState(initial.max_section_size ?? "");
  const [maxLabGroupSize, setMaxLabGroupSize] = useState(initial.max_lab_group_size ?? "");
  const [days, setDays] = useState(() => new Set(initial.days ?? []));
  const [periods, setPeriods] = useState(() => {
    const parsed = parsePeriods(initial.periods);
    return parsed.length ? parsed : [{ start: "09:00", end: "10:00" }];
  });
  const [lunchMode, setLunchMode] = useState(initial.lunch_mode || "preferred");
  const [lunchWindow, setLunchWindow] = useState(() => new Set(initial.lunch_window ?? [2, 3, 4]));
  const [breakAfter, setBreakAfter] = useState(
    initial.break_after_periods ? String(initial.break_after_periods) : "3"
  );
  const [limitConsecutive, setLimitConsecutive] = useState(Boolean(initial.max_consecutive_teaching));
  const [maxConsecutive, setMaxConsecutive] = useState(
    initial.max_consecutive_teaching ? String(initial.max_consecutive_teaching) : "3"
  );
  // quick generator
  const [genStart, setGenStart] = useState(periods[0]?.start || "09:00");
  const [genLength, setGenLength] = useState("60");
  const [genCount, setGenCount] = useState(String(periods.length || 7));

  function updatePeriod(i, field, value) {
    setPeriods((prev) => {
      const next = prev.map((p) => ({ ...p }));
      next[i][field] = value;
      // Keep the day contiguous: editing an end time nudges the next start.
      if (field === "end" && next[i + 1] && toMinutes(next[i + 1].start) !== null) {
        const gap = toMinutes(prev[i + 1].start) - toMinutes(prev[i].end);
        if (gap === 0) next[i + 1].start = value;
      }
      return next;
    });
  }

  function addPeriod() {
    setPeriods((prev) => {
      const last = prev[prev.length - 1];
      const lastStart = toMinutes(last?.start);
      const lastEnd = toMinutes(last?.end);
      const len = lastStart !== null && lastEnd !== null && lastEnd > lastStart ? lastEnd - lastStart : 60;
      const start = lastEnd ?? 9 * 60;
      return [...prev, { start: fromMinutes(start), end: fromMinutes(start + len) }];
    });
  }

  function removePeriod(i) {
    setPeriods((prev) => prev.filter((_, idx) => idx !== i));
    setLunchWindow((prev) => {
      const next = new Set();
      for (const p of prev) {
        if (p < i) next.add(p);
        else if (p > i) next.add(p - 1);
      }
      return next;
    });
  }

  function generatePeriods() {
    const start = toMinutes(genStart);
    const len = Number(genLength);
    const count = Number(genCount);
    if (start === null || !(len > 0) || !(count > 0) || count > 16) {
      toast.error("Enter a start time, a length in minutes and 1–16 periods.");
      return;
    }
    const next = Array.from({ length: count }, (_, i) => ({
      start: fromMinutes(start + i * len),
      end: fromMinutes(start + (i + 1) * len),
    }));
    setPeriods(next);
    // Default lunch window: periods starting between 11:00 and 14:00.
    const win = new Set();
    next.forEach((p, i) => {
      const m = toMinutes(p.start);
      if (m >= 11 * 60 && m < 14 * 60) win.add(i);
    });
    setLunchWindow(win);
  }

  function toggle(setter, value, on) {
    setter((prev) => {
      const next = new Set(prev);
      if (on) next.add(value);
      else next.delete(value);
      return next;
    });
  }

  async function handleSubmit(event) {
    event.preventDefault();
    const result = await execute({
      session_name: sessionName,
      max_section_size: maxSectionSize,
      max_lab_group_size: maxLabGroupSize,
      working_days: ALL_DAYS.map(([d]) => d).filter((d) => days.has(d)),
      periods: periods.map((p) => ({ start: p.start, end: p.end })),
      lunch_mode: lunchMode,
      lunch_window: [...lunchWindow].filter((i) => i < periods.length).sort((a, b) => a - b),
      break_after_periods: lunchMode === "fixed" ? Number(breakAfter) : 0,
      max_consecutive_teaching: limitConsecutive ? maxConsecutive : null,
    });
    if (result.ok) {
      toast.success(result.data.message || "Configuration saved.");
      onSaved();
      emitOnSuccess(result, CONFIG_DOMAINS);
    } else if (result.error) {
      toast.error(result.error.message || "Could not save configuration.");
    }
  }

  const described = (id, field) => (fieldErrors[field] ? `${id}-error` : undefined);
  const weekSlots = days.size * periods.length;

  const lunchPicker = (
    <>
      <p className="mb-2 text-xs font-medium text-slate-600">Periods that can be lunch:</p>
      <div className="flex flex-wrap gap-2">
        {periods.map((p, i) => (
          <CheckChip
            key={i}
            checked={lunchWindow.has(i)}
            onChange={(on) => toggle(setLunchWindow, i, on)}
            disabled={isSubmitting}
          >
            {periodLabel(p, i)}
          </CheckChip>
        ))}
      </div>
      <FieldError id="lunch_window-error" message={fieldErrors.lunch_window} />
    </>
  );

  return (
    <form onSubmit={handleSubmit} className="space-y-5">
      <MutationFailure error={error} />
      <Panel title="Session / General">
        <ConfigField id="session_name" label="Session name" error={fieldErrors.session_name}>
          <Input
            id="session_name"
            value={sessionName}
            onChange={(e) => setSessionName(e.target.value)}
            disabled={isSubmitting}
            aria-describedby={described("session_name", "session_name")}
          />
        </ConfigField>
      </Panel>

      <Panel title="Capacity" description="How cohorts are split into sections and lab groups.">
        <div className="grid gap-4 sm:grid-cols-2">
          <ConfigField id="max_section_size" label="Max section size" error={fieldErrors.max_section_size}>
            <Input
              id="max_section_size"
              type="number"
              min="1"
              required
              value={maxSectionSize}
              onChange={(e) => setMaxSectionSize(e.target.value)}
              disabled={isSubmitting}
              aria-describedby={described("max_section_size", "max_section_size")}
            />
          </ConfigField>
          <ConfigField id="max_lab_group_size" label="Max lab group size" error={fieldErrors.max_lab_group_size}>
            <Input
              id="max_lab_group_size"
              type="number"
              min="1"
              required
              value={maxLabGroupSize}
              onChange={(e) => setMaxLabGroupSize(e.target.value)}
              disabled={isSubmitting}
              aria-describedby={described("max_lab_group_size", "max_lab_group_size")}
            />
          </ConfigField>
        </div>
      </Panel>

      <Panel title="Working days" description="Days on which classes can be scheduled.">
        <fieldset aria-describedby={described("working_days", "working_days")}>
          <legend className="sr-only">Working days</legend>
          <div className="flex flex-wrap gap-2">
            {ALL_DAYS.map(([short, long]) => (
              <CheckChip
                key={short}
                title={long}
                checked={days.has(short)}
                onChange={(on) => toggle(setDays, short, on)}
                disabled={isSubmitting}
              >
                {short}
              </CheckChip>
            ))}
          </div>
          <FieldError id="working_days-error" message={fieldErrors.working_days} />
        </fieldset>
      </Panel>

      <Panel
        title="Periods"
        description={`${periods.length} periods a day · ${weekSlots} teaching slots a week`}
      >
        <div className="space-y-4">
          <div className="overflow-hidden rounded-lg border border-slate-200">
            <table className="w-full text-sm">
              <thead className="bg-slate-50 text-left text-xs font-medium uppercase tracking-wide text-slate-500">
                <tr>
                  <th className="px-3 py-2 w-12">#</th>
                  <th className="px-3 py-2">Starts</th>
                  <th className="px-3 py-2">Ends</th>
                  <th className="px-3 py-2 hidden sm:table-cell">Length</th>
                  <th className="px-3 py-2 w-10" aria-label="Remove" />
                </tr>
              </thead>
              <tbody>
                {periods.map((p, i) => {
                  const len = toMinutes(p.end) - toMinutes(p.start);
                  const bad = !(len > 0) || (i > 0 && toMinutes(p.start) < toMinutes(periods[i - 1].end));
                  return (
                    <tr key={i} className={cn("border-t border-slate-100", bad && "bg-red-50")}>
                      <td className="px-3 py-1.5 tabular-nums text-slate-500">{i + 1}</td>
                      <td className="px-3 py-1.5">
                        <Input
                          type="time"
                          aria-label={`Period ${i + 1} start`}
                          value={p.start}
                          onChange={(e) => updatePeriod(i, "start", e.target.value)}
                          disabled={isSubmitting}
                          className="h-8 w-[7.5rem]"
                        />
                      </td>
                      <td className="px-3 py-1.5">
                        <Input
                          type="time"
                          aria-label={`Period ${i + 1} end`}
                          value={p.end}
                          onChange={(e) => updatePeriod(i, "end", e.target.value)}
                          disabled={isSubmitting}
                          className="h-8 w-[7.5rem]"
                        />
                      </td>
                      <td className="px-3 py-1.5 hidden sm:table-cell text-xs text-slate-500 tabular-nums">
                        {len > 0 ? `${len} min` : "—"}
                      </td>
                      <td className="px-2 py-1.5 text-right">
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          aria-label={`Remove period ${i + 1}`}
                          onClick={() => removePeriod(i)}
                          disabled={isSubmitting || periods.length <= 1}
                        >
                          <Trash2 className="size-4" aria-hidden="true" />
                        </Button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <FieldError id="periods-error" message={fieldErrors.periods} />
          <div className="flex flex-wrap items-end gap-3">
            <Button type="button" variant="outline" size="sm" onClick={addPeriod} disabled={isSubmitting || periods.length >= 16}>
              <Plus aria-hidden="true" />
              Add period
            </Button>
            <span className="hidden sm:inline text-xs text-slate-400">or fill the day:</span>
            <div className="flex flex-wrap items-end gap-2 rounded-lg border border-dashed border-slate-300 p-2">
              <label className="text-xs text-slate-600">
                Start
                <Input type="time" value={genStart} onChange={(e) => setGenStart(e.target.value)} className="mt-1 h-8 w-[7rem]" disabled={isSubmitting} />
              </label>
              <label className="text-xs text-slate-600">
                Minutes each
                <Input type="number" min="10" max="240" value={genLength} onChange={(e) => setGenLength(e.target.value)} className="mt-1 h-8 w-20" disabled={isSubmitting} />
              </label>
              <label className="text-xs text-slate-600">
                Periods
                <Input type="number" min="1" max="16" value={genCount} onChange={(e) => setGenCount(e.target.value)} className="mt-1 h-8 w-16" disabled={isSubmitting} />
              </label>
              <Button type="button" size="sm" variant="secondary" onClick={generatePeriods} disabled={isSubmitting}>
                <Wand2 aria-hidden="true" />
                Generate
              </Button>
            </div>
          </div>
        </div>
      </Panel>

      <Panel title="Lunch break" description="How lunch is handled for teachers and sections.">
        <div className="grid gap-2.5" role="radiogroup" aria-label="Lunch break">
          <RadioCard
            name="lunch_mode"
            value="preferred"
            checked={lunchMode === "preferred"}
            onChange={setLunchMode}
            disabled={isSubmitting}
            title="Lunch every day where possible (recommended)"
            description="Everyone gets a free period in the lunch window each day, but lunch may be skipped on a few days when that's the only way to fit every class."
          >
            {lunchPicker}
          </RadioCard>
          <RadioCard
            name="lunch_mode"
            value="flexible"
            checked={lunchMode === "flexible"}
            onChange={setLunchMode}
            disabled={isSubmitting}
            title="Lunch every day, always"
            description="Every teacher and every section must get a free period in the lunch window every day, even if that means some classes can't fit."
          >
            {lunchPicker}
          </RadioCard>
          <RadioCard
            name="lunch_mode"
            value="fixed"
            checked={lunchMode === "fixed"}
            onChange={setLunchMode}
            disabled={isSubmitting}
            title="Fixed time"
            description="Everyone breaks at the same time; no class (or lab block) runs across it."
          >
            <Label htmlFor="break_after" className="text-xs">Lunch comes after</Label>
            <select
              id="break_after"
              value={breakAfter}
              onChange={(e) => setBreakAfter(e.target.value)}
              disabled={isSubmitting}
              className="mt-1 h-9 w-full max-w-xs rounded-md border border-slate-300 bg-white px-2 text-sm"
            >
              {periods.slice(0, -1).map((p, i) => (
                <option key={i} value={String(i + 1)}>
                  Period {i + 1} (ends {p.end || "?"})
                </option>
              ))}
            </select>
            <FieldError id="break_after_periods-error" message={fieldErrors.break_after_periods} />
          </RadioCard>
          <RadioCard
            name="lunch_mode"
            value="none"
            checked={lunchMode === "none"}
            onChange={setLunchMode}
            disabled={isSubmitting}
            title="No lunch rule"
            description="Classes may fill any period."
          />
        </div>
      </Panel>

      <Panel title="Teacher workload" description="There is no weekly hours cap — teachers can take whatever load you assign.">
        <div className="space-y-3">
          <label className="flex items-start gap-3 text-sm">
            <input
              type="checkbox"
              className="mt-0.5 size-4 accent-[#0F172A]"
              checked={limitConsecutive}
              onChange={(e) => setLimitConsecutive(e.target.checked)}
              disabled={isSubmitting}
            />
            <span>
              <span className="font-medium text-slate-900">Limit back-to-back teaching</span>
              <span className="block text-xs text-slate-500">
                Require a free period after a run of classes. Off = teachers can teach any number of periods in a row.
              </span>
            </span>
          </label>
          {limitConsecutive ? (
            <ConfigField
              id="max_consecutive_teaching"
              label="Max periods in a row"
              error={fieldErrors.max_consecutive_teaching}
            >
              <Input
                id="max_consecutive_teaching"
                type="number"
                min="1"
                max={periods.length}
                required
                value={maxConsecutive}
                onChange={(e) => setMaxConsecutive(e.target.value)}
                disabled={isSubmitting}
                className="w-28"
              />
            </ConfigField>
          ) : null}
        </div>
      </Panel>

      <div className="sticky bottom-0 -mx-1 flex items-center gap-3 border-t border-slate-200 bg-white/90 px-1 py-3 backdrop-blur">
        <Button type="submit" disabled={isSubmitting}>
          {isSubmitting ? "Saving…" : "Save settings"}
        </Button>
        <span className="text-xs text-slate-500">Changes apply to the next timetable you generate.</span>
      </div>
    </form>
  );
}

const RESET_OPTIONS = [
  {
    scope: "all",
    title: "Everything",
    description: "Rooms, teachers, programs, sections, subjects, assignments and the timetable.",
  },
  {
    scope: "workload",
    title: "Workload only",
    description: "Programs, sections, subjects, teachers, assignments and the timetable. Rooms are kept.",
  },
  { scope: "rooms", title: "Rooms only", description: "All rooms and the current timetable." },
  { scope: "timetable", title: "Timetable only", description: "The generated timetable and locked slots. Your data is kept." },
];

/** Danger zone: wipe institution data to start fresh (settings/accounts kept). */
function DangerZone() {
  const toast = useToast();
  const { canEdit: isAdmin } = useAuth();
  const [open, setOpen] = useState(false);
  const [scope, setScope] = useState("all");
  const [typed, setTyped] = useState("");
  const { execute, isSubmitting, error } = useMutation(resetData);

  async function handleConfirm() {
    const res = await execute(scope);
    if (res.ok) {
      toast.success(res.data.message || "Data deleted.", { title: "Deleted" });
      emitOnSuccess(res, ALL_DATA_DOMAINS);
      setOpen(false);
      setTyped("");
    }
  }

  const chosen = RESET_OPTIONS.find((o) => o.scope === scope);
  return (
    <Panel
      title="Delete data"
      description="Clear out demo or old data before loading your own. Settings and user accounts are never deleted."
      className="border-red-200"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-slate-600">This can't be undone.</p>
        <Button
          type="button"
          variant="destructive"
          onClick={() => setOpen(true)}
          disabled={!isAdmin}
          title={!isAdmin ? "Admin or coordinator role required" : undefined}
        >
          <Trash2 aria-hidden="true" />
          Delete data…
        </Button>
      </div>
      <Dialog
        open={open}
        onOpenChange={(v) => {
          if (!isSubmitting) {
            setOpen(v);
            setTyped("");
          }
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete data</DialogTitle>
            <DialogDescription>Choose what to delete. Settings and accounts stay.</DialogDescription>
          </DialogHeader>
          <div className="grid gap-2" role="radiogroup" aria-label="What to delete">
            {RESET_OPTIONS.map((o) => (
              <RadioCard
                key={o.scope}
                name="reset_scope"
                value={o.scope}
                checked={scope === o.scope}
                onChange={setScope}
                disabled={isSubmitting}
                title={o.title}
                description={o.description}
              />
            ))}
          </div>
          <div className="mt-1">
            <Label htmlFor="reset-confirm">
              Type <span className="font-mono font-semibold">DELETE</span> to confirm
            </Label>
            <Input
              id="reset-confirm"
              className="mt-1.5"
              value={typed}
              autoComplete="off"
              onChange={(e) => setTyped(e.target.value)}
              disabled={isSubmitting}
            />
          </div>
          <MutationFailure error={error} />
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setOpen(false)} disabled={isSubmitting}>
              Cancel
            </Button>
            <Button
              type="button"
              variant="destructive"
              onClick={handleConfirm}
              disabled={typed.trim() !== "DELETE" || isSubmitting}
            >
              {isSubmitting ? "Deleting…" : `Delete ${chosen?.title.toLowerCase() ?? ""}`}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Panel>
  );
}

export function ConfigPage() {
  const { data: config, error, isLoading, retry } = useApi(getConfig, ["config"]);

  if (isLoading && !config) {
    return (
      <Page title="Configuration" subtitle="Scheduling configuration for this institution.">
        <PageLoading rows={6} label="Loading configuration…" />
      </Page>
    );
  }

  if (error && !config) {
    return (
      <Page title="Configuration" subtitle="Scheduling configuration for this institution.">
        <QueryError error={error} onRetry={retry} />
      </Page>
    );
  }

  return (
    <Page
      title="Configuration"
      subtitle={config.session_name || "Scheduling configuration for this institution."}
      actions={<ConfigInfoDrawer />}
    >
      <div className="max-w-[720px]">
        <ConfigForm key={config.id} initial={config} onSaved={retry} />
        <div className="mt-8">
          <DangerZone />
        </div>
      </div>
    </Page>
  );
}
