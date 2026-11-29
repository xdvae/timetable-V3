import { useState } from "react";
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
import { LoadWarning, MutationFailure } from "@/components/feedback/mutation.jsx";
import { emitOnSuccess, REASSIGN_DOMAINS } from "@/lib/propagation.js";
import { useMutation } from "@/hooks/use-mutation.js";
import { useToast } from "@/hooks/use-toast.js";
import {
  reassignFaculty,
  validateReassignFaculty,
} from "@/services/api/assignments.js";
import { assignmentLabel } from "./assignment-helpers.js";

export function ReassignFacultyDialog({ open, onOpenChange, onApplied, assignment, faculty }) {
  const toast = useToast();
  const options = (faculty ?? []).filter(
    (member) => String(member.id) !== String(assignment.faculty_id)
  );
  const [targetId, setTargetId] = useState(
    options[0] != null ? String(options[0].id) : ""
  );
  const [phase, setPhase] = useState("select");
  const [validResult, setValidResult] = useState(null);
  const validate = useMutation(({ assignmentId, facultyId }) =>
    validateReassignFaculty(assignmentId, facultyId)
  );
  const apply = useMutation(({ assignmentId, facultyId }) =>
    reassignFaculty(assignmentId, facultyId)
  );
  const busy = validate.isSubmitting || apply.isSubmitting;
  const target = (faculty ?? []).find((member) => String(member.id) === targetId);

  function handleTargetChange(nextId) {
    setTargetId(nextId);
    setPhase("select");
    setValidResult(null);
    validate.reset();
    apply.reset();
  }

  function handleBack() {
    setPhase("select");
    apply.reset();
  }

  async function handleValidate(event) {
    event.preventDefault();
    const result = await validate.execute({
      assignmentId: assignment.id,
      facultyId: targetId,
    });
    if (result.ok) {
      setValidResult(result.data);
      setPhase("confirm");
    } else if (result.error) {
      toast.error(result.error.message || "Could not validate reassignment.");
    }
  }

  async function handleConfirm() {
    const result = await apply.execute({
      assignmentId: assignment.id,
      facultyId: targetId,
    });
    if (result.ok) {
      toast.success(result.data.message || "Faculty reassigned.");
      const warning = result.data?.result?.warning;
      if (warning?.exceeded) {
        toast.warning(warning.message || "Weekly load exceeded.", { title: "Weekly load" });
      }
      onApplied();
      // Phase 6P: ownership + class faculty labels + loads changed. A true
      // noop writes nothing and emits nothing. Validation never reaches here.
      emitOnSuccess(result, REASSIGN_DOMAINS);
    } else if (result.error) {
      toast.error(result.error.message || "Could not reassign faculty.");
    }
  }

  return (
    <Dialog open={open} onOpenChange={busy ? undefined : onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Reassign faculty</DialogTitle>
          <DialogDescription>
            {assignmentLabel(assignment)} · {assignment.periods_per_week} hrs/week
          </DialogDescription>
        </DialogHeader>
        {phase === "select" ? (
          <form onSubmit={handleValidate} className="space-y-4">
            <MutationFailure error={validate.error} />
            {options.length === 0 ? (
              <p className="text-sm font-medium text-signal" role="alert">
                No other faculty available for reassignment.
              </p>
            ) : (
              <div>
                <Label htmlFor="reassign-faculty">New faculty</Label>
                <Select value={targetId} onValueChange={handleTargetChange} disabled={busy}>
                  <SelectTrigger id="reassign-faculty" className="mt-1.5">
                    <SelectValue placeholder="Select faculty" />
                  </SelectTrigger>
                  <SelectContent>
                    {options.map((member) => (
                      <SelectItem key={member.id} value={String(member.id)}>
                        {member.name} — {member.weekly_load ?? 0} hrs/wk currently
                        {member.weekly_max_hours ? ` (max ${member.weekly_max_hours})` : ""}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}
            <p className="text-xs text-muted-foreground">
              Current faculty: {assignment.faculty_name}. Validation runs first — nothing
              changes until you confirm.
            </p>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>
                Cancel
              </Button>
              <Button type="submit" disabled={busy || !targetId}>
                {validate.isSubmitting ? "Validating…" : "Validate Reassignment"}
              </Button>
            </DialogFooter>
          </form>
        ) : validResult?.noop ? (
          <div className="space-y-4">
            <p className="text-sm text-muted-foreground">
              This assignment already uses {assignment.faculty_name}; nothing to change.
            </p>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
                Close
              </Button>
            </DialogFooter>
          </div>
        ) : (
          <div className="space-y-4">
            <MutationFailure error={apply.error} />
            <div className="rounded-lg border px-4 py-3 text-sm">
              <p className="font-medium text-ink">{assignmentLabel(assignment)}</p>
              <p className="mt-1 text-muted-foreground">Current: {assignment.faculty_name}</p>
              <p className="text-muted-foreground">New: {target?.name ?? "—"}</p>
            </div>
            <LoadWarning warning={validResult?.warning} />
            <p className="text-xs text-muted-foreground">
              Existing timetable placements stay in their current periods. Only the
              assignment&apos;s faculty changes — the timetable is not regenerated.
            </p>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={handleBack} disabled={busy}>
                Back
              </Button>
              <Button type="button" onClick={handleConfirm} disabled={busy}>
                {apply.isSubmitting ? "Reassigning…" : "Confirm Reassignment"}
              </Button>
            </DialogFooter>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

/**
 * Swap two assignments' faculties atomically via the dedicated swap API
 * (never two reassignments). Dry-run first with failures grouped by
 * swap_side, then confirm and apply. Refresh is owned by the parent.
 */
