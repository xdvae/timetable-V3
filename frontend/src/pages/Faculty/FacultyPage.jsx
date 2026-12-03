import { useCallback, useMemo, useState } from "react";
import { Link, useParams } from "react-router";
import { ArrowLeft, CalendarClock, Plus, SlidersHorizontal, Trash2, UserX, Users } from "lucide-react";

import { InfoDrawerButton, InfoSpecCard } from "@/components/layout/InfoDrawerButton.jsx";
import { Page, Panel } from "@/components/layout/page.jsx";
import { EmptyState, PageLoading, QueryError } from "@/components/feedback/data-states.jsx";
import { Badge } from "@/components/ui/badge.jsx";
import { Button } from "@/components/ui/button.jsx";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table.jsx";
import { DeleteConfirmDialog, MutationError } from "@/components/feedback/mutation.jsx";
import { useApi } from "@/hooks/use-api.js";
import { useMutation } from "@/hooks/use-mutation.js";
import { useToast } from "@/hooks/use-toast.js";
import { emitOnSuccess, FACULTY_DOMAINS, PREFERENCE_DOMAINS } from "@/lib/propagation.js";
import {
  deleteFaculty,
  replaceFacultyWithPlaceholder,
  deleteFacultyPreference,
  getFaculty,
  getFacultyAvailability,
  getFacultyPreferences,
  saveFacultyAvailability,
} from "@/services/api/faculty.js";
import { cn } from "@/lib/utils";
import { AddFacultyDialog } from "./components/FacultyDialogs.jsx";
import {
  AddPreferenceDialog,
  describePreference,
  EditPreferenceDialog,
  preferenceKindLabel,
} from "./components/PreferenceDialogs.jsx";

function FacultyTypeBadge({ facultyType }) {
  return <Badge variant="secondary">{facultyType || "regular"}</Badge>;
}

/**
 * Weekly load shown as text plus a thin bar. The bar is decorative support
 * for the numbers (which carry the meaning); over-max rows add explicit
 * "(over max)" text so color is never the only indicator.
 */
function WeeklyLoad({ load, max }) {
  const safeMax = Number(max) > 0 ? Number(max) : null;
  const ratio = safeMax ? Math.min(load / safeMax, 1) : 0;
  const overMax = safeMax !== null && load > safeMax;
  return (
    <div className="min-w-[140px]">
      <p className={cn("text-sm font-medium tabular-nums", overMax ? "text-signal" : "text-ink")}>
        {load}
        {safeMax !== null ? ` / ${safeMax} hrs` : " hrs"}
        {overMax ? <span className="ml-1 text-xs font-semibold">(over max)</span> : null}
      </p>
      {safeMax !== null ? (
        <div
          className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-muted"
          role="img"
          aria-label={`Weekly load ${load} of ${safeMax} hours${overMax ? ", over maximum" : ""}`}
        >
          <div
            className={cn("h-full rounded-full", overMax ? "bg-signal" : "bg-steel")}
            style={{ width: `${Math.round(ratio * 100)}%` }}
          />
        </div>
      ) : null}
    </div>
  );
}


export function FacultyPage() {
  const toast = useToast();
  const { data: faculty, error, isLoading, retry } = useApi(getFaculty, ["faculty"]);
  const [addOpen, setAddOpen] = useState(false);
  const [addKey, setAddKey] = useState(0);
  const [pendingDelete, setPendingDelete] = useState(null);
  const deletion = useMutation(deleteFaculty);
  const replacer = useMutation((id) => replaceFacultyWithPlaceholder(id));

  async function handleReplace(member) {
    const result = await replacer.execute(member.id);
    if (result.ok) {
      toast.success(result.data.message || "Classes moved to a to-be-announced teacher.");
      retry();
      emitOnSuccess(result, FACULTY_DOMAINS);
    } else if (result.error) {
      toast.error(result.error.message || "Could not move the classes.");
    }
  }

  function openAddDialog() {
    setAddKey((key) => key + 1);
    setAddOpen(true);
  }

  async function handleDelete() {
    if (!pendingDelete) return;
    const result = await deletion.execute(pendingDelete.id);
    if (result.ok) {
      toast.success(result.data.message || "Faculty deleted.");
      setPendingDelete(null);
      retry();
      emitOnSuccess(result, FACULTY_DOMAINS);
    } else if (result.error) {
      toast.error(result.error.message || "Could not delete faculty.");
    }
  }

  if (isLoading && !faculty) {
    return (
      <Page title="Faculty" subtitle="Roster, weekly loads, availability, and soft scheduling preferences.">
        <PageLoading rows={6} label="Loading faculty…" />
      </Page>
    );
  }

  if (error && !faculty) {
    return (
      <Page title="Faculty" subtitle="Roster, weekly loads, availability, and soft scheduling preferences.">
        <QueryError error={error} onRetry={retry} />
      </Page>
    );
  }

  return (
    <Page
      title="Faculty"
      subtitle={faculty.length === 0 ? "Roster, weekly loads, availability, and soft scheduling preferences." : `${faculty.length} faculty members`}
      actions={
        <Button onClick={openAddDialog}>
          <Plus aria-hidden="true" />
          Add Faculty
        </Button>
      }
    >
      {faculty.length === 0 ? (
        <EmptyState
          icon={Users}
          title="No faculty yet"
          description="Add your first faculty member to get started."
          action={
            <Button onClick={openAddDialog} className="mt-2">
              <Plus aria-hidden="true" />
              Add Faculty
            </Button>
          }
        />
      ) : (
        <Panel accent="steel" title="All faculty">
          <Table aria-label="Faculty roster">
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Name</TableHead>
                <TableHead scope="col">Department</TableHead>
                <TableHead scope="col">Type</TableHead>
                <TableHead scope="col">Weekly Load</TableHead>
                <TableHead scope="col">
                  <span className="sr-only">Actions</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {faculty.map((member) => (
                <TableRow key={member.id}>
                  <TableCell className="font-medium text-ink">{member.name}</TableCell>
                  <TableCell>{member.department || <span className="text-muted-foreground">—</span>}</TableCell>
                  <TableCell>
                    <FacultyTypeBadge facultyType={member.faculty_type} />
                  </TableCell>
                  <TableCell>
                    <WeeklyLoad load={member.weekly_load ?? 0} max={null} />
                  </TableCell>
                  <TableCell className="text-right">
                    <div className="flex justify-end gap-2">
                      <Button asChild variant="outline" size="sm">
                        <Link to={`/faculty/${member.id}/availability`} aria-label={`Availability for ${member.name}`}>
                          <CalendarClock aria-hidden="true" />
                          Availability
                        </Link>
                      </Button>
                      <Button asChild variant="outline" size="sm">
                        <Link to={`/faculty/${member.id}/preferences`} aria-label={`Scheduling preferences for ${member.name}`}>
                          <SlidersHorizontal aria-hidden="true" />
                          Preferences
                        </Link>
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={replacer.isSubmitting || !(member.weekly_load > 0)}
                        onClick={() => handleReplace(member)}
                        title="Teacher leaving? Move all their classes to a new 'to be announced' teacher (NF1, NF2…) in the same slots"
                        aria-label={`Move all classes of ${member.name} to a to-be-announced teacher`}
                      >
                        <UserX aria-hidden="true" />
                        Replace with TBA
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => setPendingDelete(member)}
                        aria-label={`Delete faculty ${member.name}`}
                      >
                        <Trash2 aria-hidden="true" className="text-signal" />
                        Delete
                      </Button>
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Panel>
      )}

      <AddFacultyDialog key={addKey} open={addOpen} onOpenChange={setAddOpen} onCreated={retry} />
      <DeleteConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open) {
            setPendingDelete(null);
            deletion.reset();
          }
        }}
        title={`Delete faculty ${pendingDelete?.name ?? ""}?`}
        description="The teacher is removed. Any classes they teach move to a new to-be-announced teacher (NF1, NF2…) in the same time slots, so the timetable stays as it is."
        confirmLabel="Delete"
        onConfirm={handleDelete}
        isConfirming={deletion.isSubmitting}
        error={deletion.error}
      />
    </Page>
  );
}

export function FacultyAvailabilityPage() {
  const toast = useToast();
  const { fid } = useParams();
  const fetcher = useCallback(() => getFacultyAvailability(fid), [fid]);
  const { data, error, isLoading, retry } = useApi(fetcher, ["faculty"]);
  const saver = useMutation((unavailable) => saveFacultyAvailability(fid, unavailable));
  const [selected, setSelected] = useState(null);

  const savedSet = useMemo(() => new Set(data?.unavailable ?? []), [data]);
  const active = selected ?? savedSet;
  const isDirty =
    selected !== null &&
    (selected.size !== savedSet.size || [...selected].some((slot) => !savedSet.has(slot)));

  function toggleSlot(key) {
    setSelected((prev) => {
      const base = prev ?? savedSet;
      const next = new Set(base);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  async function handleSave(event) {
    event.preventDefault();
    const result = await saver.execute([...active]);
    if (result.ok) {
      toast.success(result.data.message || "Availability updated.");
      setSelected(new Set(result.data.unavailable ?? [...active]));
      retry();
      emitOnSuccess(result, FACULTY_DOMAINS);
    } else if (result.error) {
      toast.error(result.error.message || "Could not save availability.");
    }
  }

  if (isLoading && !data) {
    return (
      <Page
        title="Faculty Availability"
        subtitle="Unavailable day × period slots per faculty member."
        breadcrumbs={[{ label: "Faculty", to: "/faculty" }, { label: "Availability" }]}
      >
        <PageLoading rows={6} label="Loading availability…" />
      </Page>
    );
  }

  if (error && !data) {
    return (
      <Page
        title="Faculty Availability"
        subtitle="Unavailable day × period slots per faculty member."
        breadcrumbs={[{ label: "Faculty", to: "/faculty" }, { label: "Availability" }]}
      >
        <QueryError error={error} onRetry={retry} />
      </Page>
    );
  }

  const days = data.days ?? [];
  const periods = data.periods ?? [];
  const facultyName = data.faculty?.name ?? "Faculty";

  return (
    <Page
      title={`Availability — ${facultyName}`}
      subtitle="Check the boxes for slots this faculty member is NOT available."
      breadcrumbs={[{ label: "Faculty", to: "/faculty" }, { label: facultyName }]}
    >
      <form onSubmit={handleSave}>
        <Panel accent="steel" title="Unavailable slots">
          <MutationError error={saver.error} />
          <Table aria-label={`Unavailable slots for ${facultyName}`}>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Day \ Period</TableHead>
                {periods.map((period, index) => (
                  <TableHead key={`${period}-${index}`} scope="col" className="text-center tabular-nums">
                    {index}
                    <span className="block text-[0.7rem] font-normal text-muted-foreground">{period}</span>
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {days.map((day) => (
                <TableRow key={day}>
                  <TableCell className="font-semibold text-ink">{day}</TableCell>
                  {periods.map((period, periodIndex) => {
                    const key = `${day}:${periodIndex}`;
                    const checked = active.has(key);
                    return (
                      <TableCell key={key} className="text-center">
                        <input
                          type="checkbox"
                          className="size-4 accent-[#B8873A]"
                          checked={checked}
                          onChange={() => toggleSlot(key)}
                          disabled={saver.isSubmitting}
                          aria-label={`${day} period ${periodIndex + 1} (${period}) unavailable`}
                        />
                      </TableCell>
                    );
                  })}
                </TableRow>
              ))}
            </TableBody>
          </Table>
          <div className="mt-4 flex flex-wrap items-center gap-2">
            <Button type="submit" disabled={saver.isSubmitting}>
              {saver.isSubmitting ? "Saving…" : "Save Availability"}
            </Button>
            <Button asChild variant="outline" disabled={saver.isSubmitting}>
              <Link to="/faculty">
                <ArrowLeft aria-hidden="true" />
                Cancel
              </Link>
            </Button>
            {isDirty && !saver.isSubmitting ? (
              <span className="text-xs text-muted-foreground">Unsaved changes.</span>
            ) : null}
          </div>
        </Panel>
      </form>
    </Page>
  );
}


export function FacultyPreferencesPage() {
  const toast = useToast();
  const { fid } = useParams();
  const fetcher = useCallback(() => getFacultyPreferences(fid), [fid]);
  const { data, error, isLoading, retry } = useApi(fetcher, ["preferences"]);
  const [addOpen, setAddOpen] = useState(false);
  const [addKey, setAddKey] = useState(0);
  const [editing, setEditing] = useState(null);
  const [pendingDelete, setPendingDelete] = useState(null);
  const deletion = useMutation(deleteFacultyPreference);

  async function handleDelete() {
    if (!pendingDelete) return;
    const result = await deletion.execute(pendingDelete.id);
    if (result.ok) {
      toast.success(result.data.message || "Preference deleted.");
      setPendingDelete(null);
      retry();
      emitOnSuccess(result, PREFERENCE_DOMAINS);
    } else if (result.error) {
      toast.error(result.error.message || "Could not delete preference.");
    }
  }

  if (isLoading && !data) {
    return (
      <Page
        title="Faculty Preferences"
        subtitle="Soft scheduling hints for one faculty member."
        breadcrumbs={[{ label: "Faculty", to: "/faculty" }, { label: "Preferences" }]}
      >
        <PageLoading rows={5} label="Loading preferences…" />
      </Page>
    );
  }

  if (error && !data) {
    return (
      <Page
        title="Faculty Preferences"
        subtitle="Soft scheduling hints for one faculty member."
        breadcrumbs={[{ label: "Faculty", to: "/faculty" }, { label: "Preferences" }]}
      >
        <QueryError error={error} onRetry={retry} />
      </Page>
    );
  }

  const facultyName = data.faculty?.name ?? "Faculty";
  const allDays = data.days ?? [];
  const periods = data.periods ?? [];
  const preferences = data.preferences ?? [];

  return (
    <Page
      title={`Preferences — ${facultyName}`}
      subtitle={`${preferences.length} soft preference${preferences.length === 1 ? "" : "s"} (future generations only)`}
      breadcrumbs={[{ label: "Faculty", to: "/faculty" }, { label: facultyName }]}
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <InfoDrawerButton
            title="Faculty Preferences Guide"
            description="How soft preferences influence future timetable generations."
          >
            <InfoSpecCard title="Soft Preferences — Not Unavailability" badge="Solver Hint">
              <p>
                Preferences only nudge <strong>future</strong> timetable generations toward
                convenient slots; a class may still be scheduled outside a preference when
                nothing better fits, and saving here never moves the current timetable.
              </p>
              <p>
                Hard blocks stay on the{" "}
                <Link
                  className="font-medium text-[#0F172A] underline underline-offset-4"
                  to={`/faculty/${fid}/availability`}
                >
                  availability grid
                </Link>
                , where a checked slot can never hold a class.
              </p>
            </InfoSpecCard>
          </InfoDrawerButton>
          <Button
            onClick={() => {
              setAddKey((key) => key + 1);
              setAddOpen(true);
            }}
          >
            <Plus aria-hidden="true" />
            Add Preference
          </Button>
        </div>
      }
    >
      {preferences.length === 0 ? (
        <EmptyState
          icon={SlidersHorizontal}
          title="No preferences yet"
          description="Add a preferred time window or a preferred day off. The scheduler treats them as hints, never as hard rules."
          action={
            <Button
              onClick={() => {
                setAddKey((key) => key + 1);
                setAddOpen(true);
              }}
              className="mt-2"
            >
              <Plus aria-hidden="true" />
              Add Preference
            </Button>
          }
        />
      ) : (
        <Panel accent="brass" title="Configured preferences">
          <Table aria-label={`Scheduling preferences for ${facultyName}`}>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Kind</TableHead>
                <TableHead scope="col">Preference</TableHead>
                <TableHead scope="col">Status</TableHead>
                <TableHead scope="col">
                  <span className="sr-only">Actions</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {preferences.map((pref) => (
                <TableRow key={pref.id}>
                  <TableCell className="font-medium text-ink">{preferenceKindLabel(pref.kind)}</TableCell>
                  <TableCell>{describePreference(pref, periods)}</TableCell>
                  <TableCell>
                    <Badge variant={pref.enabled ? "secondary" : "outline"}>
                      {pref.enabled ? "Enabled" : "Disabled"}
                    </Badge>
                  </TableCell>
                  <TableCell className="text-right">
                    <div className="flex justify-end gap-2">
                      <Button variant="outline" size="sm" onClick={() => setEditing(pref)}>
                        Edit
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => setPendingDelete(pref)}
                        aria-label={`Delete preference ${preferenceKindLabel(pref.kind)}`}
                      >
                        <Trash2 aria-hidden="true" className="text-signal" />
                        Delete
                      </Button>
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          <p className="mt-3 text-xs text-muted-foreground">
            Preferences affect future schedule generation, not the already-generated
            timetable. Moving a class away from a preference in the timetable editor
            remains valid.
          </p>
        </Panel>
      )}
      <AddPreferenceDialog
        key={addKey}
        open={addOpen}
        onOpenChange={setAddOpen}
        facultyId={fid}
        allDays={allDays}
        periods={periods}
        onSaved={retry}
      />
      {editing ? (
        <EditPreferenceDialog
          key={editing.id}
          preference={editing}
          onOpenChange={(next) => {
            if (next === null) setEditing(null);
          }}
          allDays={allDays}
          periods={periods}
          onSaved={retry}
        />
      ) : null}
      <DeleteConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open) {
            setPendingDelete(null);
            deletion.reset();
          }
        }}
        title="Delete this preference?"
        description="The scheduler will no longer consider it in future generations. The current timetable is unchanged."
        confirmLabel="Delete"
        onConfirm={handleDelete}
        isConfirming={deletion.isSubmitting}
        error={deletion.error}
      />
    </Page>
  );
}
