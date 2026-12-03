import { useState } from "react";
import { TriangleAlert } from "lucide-react";
import { useInRouterContext, useNavigate } from "react-router";

import { useMutation } from "@/hooks/use-mutation.js";
import { useToast } from "@/hooks/use-toast.js";
import { applyQuickFix } from "@/services/api/timetable.js";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert.jsx";
import { Button } from "@/components/ui/button.jsx";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog.jsx";
import { failureContext, getFailures, hasFieldErrors, labelFor, normalizeFailure, safeMessage } from "@/lib/failures.js";

/** Field-level backend validation message, wired for aria-describedby. */
export function FieldError({ id, message }) {
  const text = safeMessage(message, "");
  if (!text) return null;
  return (
    <p id={id} role="alert" className="mt-1 text-xs font-medium text-signal">
      {text}
    </p>
  );
}

/** General (non-field) mutation failure. Unknown backend fields land here too. */
export function MutationError({ error }) {
  if (!error) return null;
  // Phase 6Q: every failure renders through the shared normalizer, so an
  // object/array message can never surface as "[object Object]".
  const normalized = normalizeFailure(error);
  return (
    <Alert variant="destructive">
      <TriangleAlert aria-hidden="true" />
      <AlertTitle>Something went wrong</AlertTitle>
      <AlertDescription>{normalized.message}</AlertDescription>
    </Alert>
  );
}

/**
 * Compact list of structured backend validation failures. Shows the
 * backend message verbatim with a code-derived label; technical context
 * (day/period/class IDs) stays secondary. Only fields that exist are shown.
 * Plain-string entries (e.g. CSV row problems) render verbatim.
 */
/**
 * Choices offered with a problem (from the backend's details.options):
 * one-click fixes run through /api/schedule/quick-fix, links open the page
 * where the user can make the change themselves.
 */
function FailureOptions({ options }) {
  const inRouter = useInRouterContext();
  if (!Array.isArray(options) || options.length === 0) return null;
  return inRouter ? <RoutedFailureOptions options={options} /> : (
    <FailureOptionButtons options={options} navigate={(to) => window.location.assign(to)} />
  );
}

function RoutedFailureOptions({ options }) {
  const navigate = useNavigate();
  return <FailureOptionButtons options={options} navigate={navigate} />;
}

function FailureOptionButtons({ options, navigate }) {
  const toast = useToast();
  const [done, setDone] = useState({});
  const { execute, isSubmitting } = useMutation((action) => applyQuickFix(action));

  async function choose(option, index) {
    const action = option?.action || {};
    if (action.type === "link") {
      navigate(action.to);
      return;
    }
    const res = await execute(action);
    if (res.ok) {
      setDone((d) => ({ ...d, [index]: true }));
      toast.success(res.data?.message || "Done. Generate the timetable again.");
    } else if (res.error) {
      toast.error(res.error.message || "That fix couldn't be applied.");
    }
  }

  return (
    <div className="mt-2 grid gap-1.5">
      <p className="text-xs font-semibold">What you can do:</p>
      {options.map((option, index) => (
        <div key={index} className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            size="sm"
            variant={option?.action?.type === "link" ? "outline" : "default"}
            disabled={isSubmitting || done[index]}
            onClick={() => choose(option, index)}
          >
            {done[index] ? "Done ✓" : safeMessage(option?.label, "Apply")}
          </Button>
          {option?.description ? (
            <span className="text-xs opacity-80">{safeMessage(option.description, "")}</span>
          ) : null}
        </div>
      ))}
    </div>
  );
}

export function FailureList({ failures, title }) {
  if (!failures || failures.length === 0) return null;
  return (
    <Alert variant="destructive">
      <TriangleAlert aria-hidden="true" />
      <AlertTitle>{title ?? "Cannot complete this change"}</AlertTitle>
      <AlertDescription>
        <ul className="grid gap-2">
          {failures.map((failure, index) => {
            if (typeof failure === "string") {
              return (
                <li key={index}>
                  <p>{safeMessage(failure)}</p>
                </li>
              );
            }
            const context = failureContext(failure?.details);
            const message = safeMessage(failure?.message, "");
            return (
              <li key={index}>
                <p className="font-medium">{labelFor(failure?.code)}</p>
                {message ? <p>{message}</p> : null}
                {context ? <p className="text-xs opacity-80">{context}</p> : null}
                {typeof failure?.details?.fix === "string" && failure.details.fix ? (
                  <p className="mt-0.5 text-xs font-medium">How to fix: {safeMessage(failure.details.fix, "")}</p>
                ) : null}
                <FailureOptions options={failure?.details?.options} />
              </li>
            );
          })}
        </ul>
      </AlertDescription>
    </Alert>
  );
}

/**
 * Phase 6Q shared mutation-failure block: structured failures render as a
 * list, everything else as a single error. Suppresses the generic box
 * when field errors exist (those render inline beside their inputs).
 * Replaces the page-specific `getFailures ? FailureList : MutationError`
 * branching duplicated across pages.
 */
export function MutationFailure({ error, title }) {
  if (!error) return null;
  const failures = getFailures(error);
  if (failures.length > 0) return <FailureList failures={failures} title={title} />;
  if (hasFieldErrors(error)) return null;
  return <MutationError error={error} />;
}

/** Soft weekly-load notice (never a blocker). Rendered when exceeded. */
export function LoadWarning({ warning }) {
  if (!warning?.exceeded) return null;
  return (
    <Alert variant="warning">
      <TriangleAlert aria-hidden="true" />
      <AlertTitle>Weekly load warning</AlertTitle>
      <AlertDescription>{warning.message || "This change exceeds the faculty's weekly hour limit."}</AlertDescription>
    </Alert>
  );
}

/**
 * Required confirmation for every destructive delete. Uses the shadcn Dialog
 * primitive (never window.confirm). Backend dependency/conflict messages are
 * shown verbatim inside the dialog; the record stays visible on failure.
 */
export function DeleteConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel = "Delete",
  onConfirm,
  isConfirming = false,
  error = null,
}) {
  return (
    <Dialog open={open} onOpenChange={isConfirming ? undefined : onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        {error ? (
          <Alert variant="destructive">
            <TriangleAlert aria-hidden="true" />
            <AlertTitle>Delete failed</AlertTitle>
            <AlertDescription>{safeMessage(error.message)}</AlertDescription>
          </Alert>
        ) : null}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={isConfirming}>
            Cancel
          </Button>
          <Button variant="destructive" onClick={onConfirm} disabled={isConfirming}>
            {isConfirming ? "Deleting…" : confirmLabel}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
