import { useState } from "react";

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
import { CONFIG_DOMAINS, emitOnSuccess } from "@/lib/propagation.js";
import { getConfig, saveConfig } from "@/services/api/config.js";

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
            <strong>Working days:</strong> Comma-separated day names in display order (e.g.,{" "}
            <code className="rounded bg-slate-200/70 px-1 py-0.5 font-mono text-[0.7rem]">
              Mon,Tue,Wed,Thu,Fri
            </code>
            ).
          </li>
          <li>
            <strong>Periods:</strong> Pipe-separated time ranges in chronological order (e.g.,{" "}
            <code className="rounded bg-slate-200/70 px-1 py-0.5 font-mono text-[0.7rem]">
              09:00-10:00|10:00-11:00|...
            </code>
            ). Period index <code className="font-mono">0, 1, 2...</code> is used internally.
          </li>
        </ul>
      </InfoSpecCard>

      <InfoSpecCard title="Scheduling Rules" badge="Solver">
        <ul className="list-disc space-y-1.5 pl-4">
          <li>
            <strong>Lunch break after period #:</strong> For example, <code className="font-mono">3</code> places the break between period index <code className="font-mono">2</code> and <code className="font-mono">3</code>; no multi-period class may span across it. Leave blank for no break.
          </li>
          <li>
            <strong>Max consecutive teaching periods:</strong> Caps how many back-to-back periods a faculty member can teach before a break is required.
          </li>
        </ul>
      </InfoSpecCard>
    </InfoDrawerButton>
  );
}

function ConfigField({ id, label, error, children }) {
  return (
    <div>
      <Label htmlFor={id}>{label}</Label>
      <div className="mt-1.5">{children}</div>
      <FieldError id={`${id}-error`} message={error} />
    </div>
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
  const [workingDays, setWorkingDays] = useState(initial.working_days ?? "");
  const [periods, setPeriods] = useState(initial.periods ?? "");
  const [breakAfter, setBreakAfter] = useState(initial.break_after_periods ?? "");
  const [maxConsecutive, setMaxConsecutive] = useState(initial.max_consecutive_teaching ?? "");

  async function handleSubmit(event) {
    event.preventDefault();
    const result = await execute({
      session_name: sessionName,
      max_section_size: maxSectionSize,
      max_lab_group_size: maxLabGroupSize,
      working_days: workingDays,
      periods,
      break_after_periods: breakAfter,
      max_consecutive_teaching: maxConsecutive,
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
          <ConfigField
            id="max_section_size"
            label="Max section size"
            error={fieldErrors.max_section_size}
          >
            <Input
              id="max_section_size"
              type="number"
              required
              value={maxSectionSize}
              onChange={(e) => setMaxSectionSize(e.target.value)}
              disabled={isSubmitting}
              aria-describedby={described("max_section_size", "max_section_size")}
            />
          </ConfigField>
          <ConfigField
            id="max_lab_group_size"
            label="Max lab group size"
            error={fieldErrors.max_lab_group_size}
          >
            <Input
              id="max_lab_group_size"
              type="number"
              required
              value={maxLabGroupSize}
              onChange={(e) => setMaxLabGroupSize(e.target.value)}
              disabled={isSubmitting}
              aria-describedby={described("max_lab_group_size", "max_lab_group_size")}
            />
          </ConfigField>
        </div>
      </Panel>

      <Panel title="Days & Periods">
        <div className="space-y-4">
          <ConfigField id="working_days" label="Working days (comma separated)" error={fieldErrors.working_days}>
            <Input
              id="working_days"
              value={workingDays}
              onChange={(e) => setWorkingDays(e.target.value)}
              disabled={isSubmitting}
              aria-describedby={described("working_days", "working_days")}
            />
          </ConfigField>
          <ConfigField
            id="periods"
            label="Periods (pipe-separated, in order)"
            error={fieldErrors.periods}
          >
            <Input
              id="periods"
              value={periods}
              onChange={(e) => setPeriods(e.target.value)}
              disabled={isSubmitting}
              aria-describedby={described("periods", "periods")}
            />
          </ConfigField>
        </div>
      </Panel>

      <Panel title="Scheduling Rules">
        <div className="grid gap-4 sm:grid-cols-2">
          <ConfigField
            id="break_after_periods"
            label="Lunch break after period # (blank = none)"
            error={fieldErrors.break_after_periods}
          >
            <Input
              id="break_after_periods"
              type="number"
              value={breakAfter}
              onChange={(e) => setBreakAfter(e.target.value)}
              disabled={isSubmitting}
              aria-describedby={described("break_after_periods", "break_after_periods")}
            />
          </ConfigField>
          <ConfigField
            id="max_consecutive_teaching"
            label="Max consecutive teaching periods"
            error={fieldErrors.max_consecutive_teaching}
          >
            <Input
              id="max_consecutive_teaching"
              type="number"
              required
              value={maxConsecutive}
              onChange={(e) => setMaxConsecutive(e.target.value)}
              disabled={isSubmitting}
              aria-describedby={described("max_consecutive_teaching", "max_consecutive_teaching")}
            />
          </ConfigField>
        </div>
      </Panel>

      <div>
        <Button type="submit" disabled={isSubmitting}>
          {isSubmitting ? "Saving…" : "Save"}
        </Button>
      </div>
    </form>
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
      </div>
    </Page>
  );
}
