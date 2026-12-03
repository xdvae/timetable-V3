import { useState } from "react";
import { ArrowLeftRight, ClipboardCheck, Plus, Repeat, Trash2, UserX } from "lucide-react";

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
import { DeleteConfirmDialog } from "@/components/feedback/mutation.jsx";
import { ASSIGNMENT_WRITE_DOMAINS, emitOnSuccess } from "@/lib/propagation.js";
import { useApi } from "@/hooks/use-api.js";
import { useMutation } from "@/hooks/use-mutation.js";
import { useToast } from "@/hooks/use-toast.js";
import { deleteAssignment, getAssignments, moveAssignmentToPlaceholder } from "@/services/api/assignments.js";
import { AddAssignmentDialog } from "./components/AddAssignmentDialog.jsx";
import { ReassignFacultyDialog } from "./components/ReassignFacultyDialog.jsx";
import { SwapFacultyDialog } from "./components/SwapFacultyDialog.jsx";

function SessionTypeBadge({ sessionType }) {
  const isPractical = sessionType === "practical";
  return <Badge variant={isPractical ? "lab" : "theory"}>{isPractical ? "Lab" : "Theory"}</Badge>;
}

export function AssignmentsPage() {
  const toast = useToast();
  const { data, error, isLoading, retry } = useApi(getAssignments, ["assignments"]);
  const [addOpen, setAddOpen] = useState(false);
  const [addKey, setAddKey] = useState(0);
  const [pendingDelete, setPendingDelete] = useState(null);
  const deletion = useMutation(deleteAssignment);
  const toTba = useMutation((id) => moveAssignmentToPlaceholder(id));

  async function handleToTba(assignment) {
    const result = await toTba.execute(assignment.id);
    if (result.ok) {
      toast.success(result.data.message || "Moved to a to-be-announced teacher.");
      retry();
      emitOnSuccess(result, ASSIGNMENT_WRITE_DOMAINS);
    } else if (result.error) {
      toast.error(result.error.message || "Could not move this class.");
    }
  }
  const [reassignTarget, setReassignTarget] = useState(null);
  const [reassignKey, setReassignKey] = useState(0);
  const [swapOpen, setSwapOpen] = useState(false);
  const [swapKey, setSwapKey] = useState(0);

  function openAddDialog() {
    setAddKey((key) => key + 1);
    setAddOpen(true);
  }

  function openReassignDialog(assignment) {
    setReassignKey((key) => key + 1);
    setReassignTarget(assignment);
  }

  function openSwapDialog() {
    setSwapKey((key) => key + 1);
    setSwapOpen(true);
  }

  function handleReassigned() {
    setReassignTarget(null);
    retry();
  }

  function handleSwapped() {
    setSwapOpen(false);
    retry();
  }

  async function handleDelete() {
    if (!pendingDelete) return;
    const result = await deletion.execute(pendingDelete.id);
    if (result.ok) {
      toast.success(result.data.message || "Assignment deleted.");
      setPendingDelete(null);
      retry();
      emitOnSuccess(result, ASSIGNMENT_WRITE_DOMAINS);
    } else if (result.error) {
      toast.error(result.error.message || "Could not delete assignment.");
    }
  }

  if (isLoading && !data) {
    return (
      <Page
        title="Teaching Assignments"
        subtitle="Who teaches what, to which section or lab group."
      >
        <PageLoading rows={6} label="Loading teaching assignments…" />
      </Page>
    );
  }

  if (error && !data) {
    return (
      <Page
        title="Teaching Assignments"
        subtitle="Who teaches what, to which section or lab group."
      >
        <QueryError error={error} onRetry={retry} />
      </Page>
    );
  }

  const assignments = data.assignments ?? [];
  const deleteLabel = pendingDelete
    ? `${pendingDelete.faculty_name} — ${pendingDelete.subject_name} (${pendingDelete.group})`
    : "";

  return (
    <Page
      title="Teaching Assignments"
      subtitle={
        assignments.length === 0
          ? "Who teaches what, to which section or lab group."
          : `${assignments.length} ${assignments.length === 1 ? "assignment" : "assignments"} · the main input to timetable generation`
      }
      actions={
        <div className="flex gap-2">
          <Button variant="outline" onClick={openSwapDialog}>
            <ArrowLeftRight aria-hidden="true" />
            Swap Faculty
          </Button>
          <Button onClick={openAddDialog}>
            <Plus aria-hidden="true" />
            Add Assignment
          </Button>
        </div>
      }
    >
      {assignments.length === 0 ? (
        <EmptyState
          icon={ClipboardCheck}
          title="No teaching assignments yet"
          description="Add your first assignment: faculty, subject, group, session type, and weekly periods."
          action={
            <Button onClick={openAddDialog} className="mt-2">
              <Plus aria-hidden="true" />
              Add Assignment
            </Button>
          }
        />
      ) : (
        <Panel accent="steel" title="All teaching assignments">
          <Table aria-label="Teaching assignments">
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Faculty</TableHead>
                <TableHead scope="col">Subject</TableHead>
                <TableHead scope="col">Group / Section</TableHead>
                <TableHead scope="col">Session Type</TableHead>
                <TableHead scope="col">Periods / Week</TableHead>
                <TableHead scope="col">Block Length</TableHead>
                <TableHead scope="col">
                  <span className="sr-only">Actions</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {assignments.map((assignment) => (
                <TableRow key={assignment.id}>
                  <TableCell className="font-medium text-ink">{assignment.faculty_name}</TableCell>
                  <TableCell>{assignment.subject_name}</TableCell>
                  <TableCell>
                    {assignment.group}
                    {assignment.specialization_id != null ? (
                      <span className="mt-1 block">
                        <Badge variant="secondary" title="Specialization classes stay synchronized across the enrollment and cannot be moved independently.">
                          Specialization
                        </Badge>
                      </span>
                    ) : null}
                  </TableCell>
                  <TableCell>
                    <SessionTypeBadge sessionType={assignment.session_type} />
                  </TableCell>
                  <TableCell className="tabular-nums">
                    {assignment.periods_per_week} / week
                  </TableCell>
                  <TableCell className="tabular-nums">
                    {assignment.block_length} {assignment.block_length === 1 ? "period" : "periods"}
                  </TableCell>
                  <TableCell className="text-right">
                    <div className="flex justify-end gap-2">
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => openReassignDialog(assignment)}
                        aria-label={`Reassign faculty for ${assignment.faculty_name} ${assignment.subject_name} ${assignment.group}`}
                      >
                        <Repeat aria-hidden="true" />
                        Reassign
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={toTba.isSubmitting}
                        onClick={() => handleToTba(assignment)}
                        title="Give this class to a new 'to be announced' teacher (NF1, NF2…) in the same time slots"
                        aria-label={`Move ${assignment.subject_name} ${assignment.group} to a to-be-announced teacher`}
                      >
                        <UserX aria-hidden="true" />
                        To TBA
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => setPendingDelete(assignment)}
                        aria-label={`Delete assignment ${assignment.faculty_name} ${assignment.subject_name} ${assignment.group}`}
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

      <AddAssignmentDialog
        key={addKey}
        open={addOpen}
        onOpenChange={setAddOpen}
        onCreated={retry}
        options={{
          faculty: data.faculty ?? [],
          subjects: data.subjects ?? [],
          sections: data.sections ?? [],
          labGroups: data.labGroups ?? [],
          subjectDefaults: data.subjectDefaults ?? {},
        }}
      />
      <DeleteConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open) {
            setPendingDelete(null);
            deletion.reset();
          }
        }}
        title="Delete this assignment?"
        description={`${deleteLabel} will be removed. This cannot be undone.`}
        confirmLabel="Delete"
        onConfirm={handleDelete}
        isConfirming={deletion.isSubmitting}
        error={deletion.error}
      />
      {reassignTarget ? (
        <ReassignFacultyDialog
          key={reassignKey}
          open={reassignTarget !== null}
          onOpenChange={(open) => {
            if (!open) setReassignTarget(null);
          }}
          onApplied={handleReassigned}
          assignment={reassignTarget}
          faculty={data.faculty ?? []}
        />
      ) : null}
      {swapOpen ? (
        <SwapFacultyDialog
          key={swapKey}
          open={swapOpen}
          onOpenChange={setSwapOpen}
          onApplied={handleSwapped}
          assignments={assignments}
        />
      ) : null}
    </Page>
  );
}
