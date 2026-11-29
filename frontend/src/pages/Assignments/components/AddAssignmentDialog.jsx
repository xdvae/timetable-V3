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
import { Input } from "@/components/ui/input.jsx";
import { Label } from "@/components/ui/label.jsx";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select.jsx";
import { FieldError, MutationFailure } from "@/components/feedback/mutation.jsx";
import { ASSIGNMENT_WRITE_DOMAINS, emitOnSuccess } from "@/lib/propagation.js";
import { useMutation } from "@/hooks/use-mutation.js";
import { useToast } from "@/hooks/use-toast.js";
import { createAssignment } from "@/services/api/assignments.js";

/**
 * Add-assignment form mirroring the Jinja assignment form: picking a subject
 * auto-fills its usual hours (still fully editable), and the group selector
 * switches between sections (theory) and lab groups (practical). The
 * block-length rule and load accounting stay server-side.
 */
export function AddAssignmentDialog({ open, onOpenChange, onCreated, options }) {
  const toast = useToast();
  const { execute, isSubmitting, error, fieldErrors } = useMutation(createAssignment);
  const { faculty, subjects, sections, labGroups, subjectDefaults } = options;
  const [facultyId, setFacultyId] = useState(faculty[0]?.id != null ? String(faculty[0].id) : "");
  const [subjectId, setSubjectId] = useState(subjects[0]?.id != null ? String(subjects[0].id) : "");
  const [sessionType, setSessionType] = useState("theory");
  const [sectionId, setSectionId] = useState(sections[0]?.id != null ? String(sections[0].id) : "");
  const [labGroupId, setLabGroupId] = useState(labGroups[0]?.id != null ? String(labGroups[0].id) : "");
  const [periodsPerWeek, setPeriodsPerWeek] = useState("3");
  const [blockLength, setBlockLength] = useState("1");

  function applyDefaults(nextSubjectId, nextType) {
    const defaults = subjectDefaults[nextSubjectId];
    if (!defaults) return;
    if (nextType === "theory" && defaults.theory) {
      setPeriodsPerWeek(String(defaults.theory));
      setBlockLength("1");
    } else if (nextType === "practical" && defaults.practical) {
      setPeriodsPerWeek(String(defaults.practical));
      setBlockLength(String(defaults.block || 2));
    }
  }

  function handleSubjectChange(nextSubjectId) {
    setSubjectId(nextSubjectId);
    applyDefaults(nextSubjectId, sessionType);
  }

  function handleTypeChange(nextType) {
    setSessionType(nextType);
    applyDefaults(subjectId, nextType);
  }

  const missing = [];
  if (faculty.length === 0) missing.push("faculty");
  if (subjects.length === 0) missing.push("subjects");
  if (sessionType === "theory" && sections.length === 0) missing.push("sections");
  if (sessionType === "practical" && labGroups.length === 0) missing.push("lab groups");

  async function handleSubmit(event) {
    event.preventDefault();
    const result = await execute({
      faculty_id: facultyId,
      subject_id: subjectId,
      session_type: sessionType,
      section_id: sessionType === "theory" ? sectionId : "",
      lab_group_id: sessionType === "practical" ? labGroupId : "",
      periods_per_week: periodsPerWeek,
      block_length: blockLength,
    });
    if (result.ok) {
      const message = result.data.message || "Teaching assignment added.";
      if (result.data.category === "warning") toast.warning(message, { title: "Assignment added" });
      else toast.success(message, { title: "Assignment added" });
      onOpenChange(false);
      onCreated();
      // Phase 6P: assignment rows changed (load/counts derived in overview).
      // Persisted schedule rows are untouched until the next generation.
      emitOnSuccess(result, ASSIGNMENT_WRITE_DOMAINS);
    } else if (result.error) {
      toast.error(result.error.message || "Could not add assignment.");
    }
  }

  return (
    <Dialog open={open} onOpenChange={isSubmitting ? undefined : onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add assignment</DialogTitle>
          <DialogDescription>
            Who teaches what, to which section (theory) or lab group (practical), and how many
            hours/week. Picking a subject auto-fills its usual hours — still fully editable.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <MutationFailure error={error} />
          {missing.length > 0 ? (
            <p className="text-sm font-medium text-signal" role="alert">
              Add {missing.join(", ")} first before creating an assignment.
            </p>
          ) : null}
          <div>
            <Label htmlFor="assignment-faculty">Faculty</Label>
            <Select value={facultyId} onValueChange={setFacultyId} disabled={isSubmitting}>
              <SelectTrigger id="assignment-faculty" className="mt-1.5">
                <SelectValue placeholder="Select faculty" />
              </SelectTrigger>
              <SelectContent>
                {faculty.map((member) => (
                  <SelectItem key={member.id} value={String(member.id)}>
                    {member.name} — {member.weekly_load ?? 0} hrs/wk currently
                    {member.weekly_max_hours ? ` (max ${member.weekly_max_hours})` : ""}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <FieldError id="assignment-faculty-error" message={fieldErrors.faculty_id} />
          </div>
          <div>
            <Label htmlFor="assignment-subject">Subject</Label>
            <Select value={subjectId} onValueChange={handleSubjectChange} disabled={isSubmitting}>
              <SelectTrigger id="assignment-subject" className="mt-1.5">
                <SelectValue placeholder="Select a subject" />
              </SelectTrigger>
              <SelectContent>
                {subjects.map((subject) => (
                  <SelectItem key={subject.id} value={String(subject.id)}>
                    {subject.name} ({subject.program_name} {subject.year_label})
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <FieldError id="assignment-subject-error" message={fieldErrors.subject_id} />
          </div>
          <div>
            <Label htmlFor="assignment-type">Session type</Label>
            <Select value={sessionType} onValueChange={handleTypeChange} disabled={isSubmitting}>
              <SelectTrigger id="assignment-type" className="mt-1.5">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="theory">Theory</SelectItem>
                <SelectItem value="practical">Practical (Lab)</SelectItem>
              </SelectContent>
            </Select>
            <FieldError id="assignment-type-error" message={fieldErrors.session_type} />
          </div>
          {sessionType === "theory" ? (
            <div>
              <Label htmlFor="assignment-section">Section</Label>
              <Select value={sectionId} onValueChange={setSectionId} disabled={isSubmitting}>
                <SelectTrigger id="assignment-section" className="mt-1.5">
                  <SelectValue placeholder="Select a section" />
                </SelectTrigger>
                <SelectContent>
                  {sections.map((section) => (
                    <SelectItem key={section.id} value={String(section.id)}>
                      {section.name} ({section.student_count})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <FieldError id="assignment-section-error" message={fieldErrors.section_id} />
            </div>
          ) : (
            <div>
              <Label htmlFor="assignment-labgroup">Lab Group</Label>
              <Select value={labGroupId} onValueChange={setLabGroupId} disabled={isSubmitting}>
                <SelectTrigger id="assignment-labgroup" className="mt-1.5">
                  <SelectValue placeholder="Select a lab group" />
                </SelectTrigger>
                <SelectContent>
                  {labGroups.map((group) => (
                    <SelectItem key={group.id} value={String(group.id)}>
                      {group.name} ({group.student_count})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <FieldError id="assignment-labgroup-error" message={fieldErrors.lab_group_id} />
            </div>
          )}
          <div className="grid grid-cols-2 gap-4">
            <div>
              <Label htmlFor="assignment-periods">Hours/week</Label>
              <Input
                id="assignment-periods"
                className="mt-1.5"
                type="number"
                min="1"
                required
                value={periodsPerWeek}
                onChange={(e) => setPeriodsPerWeek(e.target.value)}
                disabled={isSubmitting}
                aria-describedby={fieldErrors.periods_per_week ? "assignment-periods-error" : undefined}
              />
              <FieldError id="assignment-periods-error" message={fieldErrors.periods_per_week} />
            </div>
            <div>
              <Label htmlFor="assignment-block">Block length (hrs/session)</Label>
              <Input
                id="assignment-block"
                className="mt-1.5"
                type="number"
                min="1"
                required
                value={blockLength}
                onChange={(e) => setBlockLength(e.target.value)}
                disabled={isSubmitting}
                aria-describedby={fieldErrors.block_length ? "assignment-block-error" : undefined}
              />
              <FieldError id="assignment-block-error" message={fieldErrors.block_length} />
            </div>
          </div>
          <p className="text-xs text-muted-foreground">
            1 = one-hour theory class. Labs default to a 2-hr block — set to 1 to split a lab into two
            1-hr sessions instead.
          </p>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={isSubmitting}>
              Cancel
            </Button>
            <Button type="submit" disabled={isSubmitting || missing.length > 0}>
              {isSubmitting ? "Adding…" : "Add Assignment"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
