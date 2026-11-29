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
import { useMutation } from "@/hooks/use-mutation.js";
import { useToast } from "@/hooks/use-toast.js";
import { emitOnSuccess, FACULTY_DOMAINS } from "@/lib/propagation.js";
import { createFaculty } from "@/services/api/faculty.js";

export function AddFacultyDialog({ open, onOpenChange, onCreated }) {
  const toast = useToast();
  const { execute, isSubmitting, error, fieldErrors } = useMutation(createFaculty);
  const [name, setName] = useState("");
  const [department, setDepartment] = useState("");
  const [facultyType, setFacultyType] = useState("regular");
  const [weeklyMaxHours, setWeeklyMaxHours] = useState("24");

  async function handleSubmit(event) {
    event.preventDefault();
    const result = await execute({
      name,
      department,
      faculty_type: facultyType,
      weekly_max_hours: weeklyMaxHours,
    });
    if (result.ok) {
      toast.success(result.data.message || "Faculty added.");
      onOpenChange(false);
      onCreated();
      emitOnSuccess(result, FACULTY_DOMAINS);
    } else if (result.error) {
      toast.error(result.error.message || "Could not add faculty.");
    }
  }

  return (
    <Dialog open={open} onOpenChange={isSubmitting ? undefined : onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add faculty</DialogTitle>
          <DialogDescription>Roster entry with type and weekly hour limit.</DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <MutationFailure error={error} />
          <div>
            <Label htmlFor="faculty-name">Name</Label>
            <Input
              id="faculty-name"
              className="mt-1.5"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              disabled={isSubmitting}
              aria-describedby={fieldErrors.name ? "faculty-name-error" : undefined}
            />
            <FieldError id="faculty-name-error" message={fieldErrors.name} />
          </div>
          <div>
            <Label htmlFor="faculty-department">Department</Label>
            <Input
              id="faculty-department"
              className="mt-1.5"
              value={department}
              onChange={(e) => setDepartment(e.target.value)}
              disabled={isSubmitting}
              aria-describedby={fieldErrors.department ? "faculty-department-error" : undefined}
            />
            <FieldError id="faculty-department-error" message={fieldErrors.department} />
          </div>
          <div>
            <Label htmlFor="faculty-type">Type</Label>
            <Select value={facultyType} onValueChange={setFacultyType} disabled={isSubmitting}>
              <SelectTrigger id="faculty-type" className="mt-1.5">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="regular">Regular</SelectItem>
                <SelectItem value="inter-department">Inter-department</SelectItem>
                <SelectItem value="visiting">Visiting</SelectItem>
              </SelectContent>
            </Select>
            <FieldError id="faculty-type-error" message={fieldErrors.faculty_type} />
          </div>
          <div>
            <Label htmlFor="faculty-max-hours">Weekly max hours</Label>
            <Input
              id="faculty-max-hours"
              className="mt-1.5"
              type="number"
              value={weeklyMaxHours}
              onChange={(e) => setWeeklyMaxHours(e.target.value)}
              disabled={isSubmitting}
              aria-describedby={fieldErrors.weekly_max_hours ? "faculty-max-hours-error" : undefined}
            />
            <FieldError id="faculty-max-hours-error" message={fieldErrors.weekly_max_hours} />
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={isSubmitting}>
              Cancel
            </Button>
            <Button type="submit" disabled={isSubmitting}>
              {isSubmitting ? "Adding…" : "Add Faculty"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

