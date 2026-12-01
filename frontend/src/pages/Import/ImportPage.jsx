import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import {
  Check,
  ChevronDown,
  CircleAlert,
  CircleCheck,
  Copy,
  Download,
  FileSpreadsheet,
  Sparkles,
  Upload,
  X,
} from "lucide-react";

import { InfoDrawerButton, InfoSpecCard } from "@/components/layout/InfoDrawerButton.jsx";
import { Page, Panel } from "@/components/layout/page.jsx";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert.jsx";
import { Button } from "@/components/ui/button.jsx";
import { ButtonGroup } from "@/components/ui/button-group.jsx";
import {
  Carousel,
  CarouselContent,
  CarouselItem,
} from "@/components/ui/carousel.jsx";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu.jsx";
import { useToast } from "@/hooks/use-toast.js";
import { getImportRowErrors, safeMessage } from "@/lib/failures.js";
import { ALL_DATA_DOMAINS, emitOnSuccess, IMPORT_WORKLOAD_DOMAINS, ROOMS_DOMAINS } from "@/lib/propagation.js";
import { cn } from "@/lib/utils.js";
import { downloadSample, importRoomsCsv, importWorkloadCsv } from "@/services/api/import.js";

const MAX_SHOWN_ERRORS = 10;

const ROOMS_CSV_FORMAT = "name,room_type,capacity,equipment_count";
const WORKLOAD_CSV_FORMAT =
  "program,year_label,section,total_students,faculty_name,faculty_type,subject_code,subject_name,session_type,credits,periods_per_week,block_length";

const ROOMS_AI_PROMPT = `Convert my room list into a valid CSV matching UniSchedule's exact Rooms CSV schema.

Required columns in exact order:
1. name (string, unique room identifier, e.g., "Room 101" or "CS Lab 1")
2. room_type (allowed values: "theory" or "lab" only)
3. capacity (positive integer, seating capacity)
4. equipment_count (optional positive integer for "lab" rows only; leave blank for "theory" rooms)

Output rules:
- Output ONLY raw CSV text starting with the header row: ${ROOMS_CSV_FORMAT}
- Do not include extra columns, explanations, or markdown code fences.`;

const WORKLOAD_AI_PROMPT = `Convert my faculty loadsheet into a valid CSV matching UniSchedule's exact Workload CSV schema.

Required columns in exact order:
1. program (string, e.g., "B.Tech CSE")
2. year_label (string, e.g., "Year 1" or "Sem 3")
3. section (string, exact section name, e.g., "A")
4. total_students (positive integer, total student headcount in the section)
5. faculty_name (string, instructor name)
6. faculty_type (string, e.g., "regular" or "visiting")
7. subject_code (string, e.g., "CS201")
8. subject_name (string, full subject title)
9. session_type (allowed values: "theory" or "practical" only)
10. credits (positive number/integer)
11. periods_per_week (positive integer, weekly periods required)
12. block_length (positive integer, consecutive periods per session, e.g., 1 for theory, 2 for practical)

Output rules:
- Output ONLY raw CSV text starting with the header row: ${WORKLOAD_CSV_FORMAT}
- Do not include extra columns, summary rows, explanations, or markdown code fences.`;

function isCsvFile(file) {
  return file != null && /\.csv$/i.test(file.name || "");
}

function formatFileSize(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

async function copyTextSafe(text) {
  if (navigator?.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.select();
  document.execCommand("copy");
  document.body.removeChild(textarea);
}

function SplitCopyButton({ formatText, promptText, label }) {
  const toast = useToast();
  const [copied, setCopied] = useState(false);
  const timerRef = useRef(null);

  useEffect(() => {
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, []);

  async function handleCopy(text, what) {
    try {
      await copyTextSafe(text);
      if (what === "format") {
        setCopied(true);
        if (timerRef.current) clearTimeout(timerRef.current);
        timerRef.current = setTimeout(() => setCopied(false), 2000);
      }
      toast.success(
        what === "prompt"
          ? `${label} AI prompt copied to clipboard.`
          : `${label} CSV header copied to clipboard.`
      );
    } catch {
      toast.error("Could not copy to clipboard.");
    }
  }

  return (
    <ButtonGroup>
      <Button
        type="button"
        variant="outline"
        size="sm"
        onClick={() => handleCopy(formatText, "format")}
        className="h-7 px-2.5 text-xs font-medium"
      >
        {copied ? (
          <>
            <Check className="size-3.5 text-emerald-700" aria-hidden="true" />
            Copied
          </>
        ) : (
          <>
            <Copy className="size-3.5" aria-hidden="true" />
            Copy
          </>
        )}
      </Button>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            type="button"
            variant="outline"
            size="sm"
            aria-label={`More copy options for ${label}`}
            className="h-7 px-1.5"
          >
            <ChevronDown className="size-3.5" aria-hidden="true" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-44">
          <DropdownMenuItem onClick={() => handleCopy(formatText, "format")}>
            <Copy className="size-3.5" aria-hidden="true" />
            Copy format
          </DropdownMenuItem>
          <DropdownMenuItem onClick={() => handleCopy(promptText, "prompt")}>
            <Sparkles className="size-3.5" aria-hidden="true" />
            Copy prompt
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </ButtonGroup>
  );
}

function ImportInfoDrawer() {
  return (
    <InfoDrawerButton
      title="CSV Import Specifications"
      description="Required columns, formatting rules, and AI prompt helpers for preparing CSV data."
    >
      <InfoSpecCard
        title="Rooms CSV Columns"
        action={
          <SplitCopyButton
            label="Rooms CSV"
            formatText={ROOMS_CSV_FORMAT}
            promptText={ROOMS_AI_PROMPT}
          />
        }
      >
        <p className="mb-2">
          Theory classrooms and laboratories with their seating and equipment capacities:
        </p>
        <div className="rounded-md border border-slate-200 bg-white p-2.5 font-mono text-[0.72rem] text-slate-900 break-all select-all">
          name, room_type (theory/lab), capacity, equipment_count (optional, labs only)
        </div>
        <p className="mt-2 text-[11px] text-slate-500">
          Existing rooms are matched by name and updated in place.
        </p>
      </InfoSpecCard>

      <InfoSpecCard
        title="Workload CSV Columns"
        action={
          <SplitCopyButton
            label="Workload CSV"
            formatText={WORKLOAD_CSV_FORMAT}
            promptText={WORKLOAD_AI_PROMPT}
          />
        }
      >
        <p className="mb-2">One row per teaching assignment (matching a Faculty Load Sheet):</p>
        <div className="rounded-md border border-slate-200 bg-white p-2.5 font-mono text-[0.72rem] text-slate-900 break-all select-all">
          program, year_label, section, total_students, faculty_name, faculty_type, subject_code,
          subject_name, session_type (theory/practical), credits, periods_per_week, block_length
        </div>
        <p className="mt-2 text-[11px] text-slate-500">
          Practical rows automatically fan out into one assignment per auto-generated lab group.
        </p>
      </InfoSpecCard>

      <InfoSpecCard title="Section & Lab Group Rules" badge="Auto-generation">
        <ul className="list-disc space-y-1 pl-4">
          <li>
            <code className="rounded bg-slate-200/70 px-1 py-0.5 font-mono text-[0.7rem]">
              section
            </code>{" "}
            should be an exact section name with its real student count in{" "}
            <code className="rounded bg-slate-200/70 px-1 py-0.5 font-mono text-[0.7rem]">
              total_students
            </code>
            .
          </li>
          <li>
            Lab groups are automatically created using the{" "}
            <Link to="/config" className="font-medium text-[#0F172A] underline underline-offset-4">
              Config
            </Link>{" "}
            max lab group size when the section is first imported.
          </li>
        </ul>
      </InfoSpecCard>

      <InfoSpecCard title="Safe Re-uploading & Validation" badge="Non-destructive">
        <ul className="list-disc space-y-1 pl-4">
          <li>
            Re-uploading is safe — existing rooms, faculty, subjects, sections, and assignments are
            matched by name without duplicates.
          </li>
          <li>Only <code>.csv</code> files are accepted. Files are validated row-by-row on the server.</li>
          <li>Row issues are displayed clearly without blocking valid rows.</li>
        </ul>
      </InfoSpecCard>

      <InfoSpecCard title="Next Steps" badge="Timetable">
        <p>
          After uploading both Rooms and Workload files, go to{" "}
          <Link to="/timetable" className="font-medium text-[#0F172A] underline underline-offset-4">
            Timetable
          </Link>{" "}
          and click <strong>Generate</strong>.
        </p>
      </InfoSpecCard>
    </InfoDrawerButton>
  );
}

/**
 * One CSV upload card with a drag-and-drop dropzone. Parsing/validation/import
 * semantics stay entirely in the backend (csv_import.py).
 */
function ImportCard({
  inputId,
  title,
  description,
  upload,
  successTitle,
  sampleHref,
  sampleLabel,
  invalidateOn,
  replaceLabel,
  replaceHint,
}) {
  const toast = useToast();
  const [replace, setReplace] = useState(true);
  const inputRef = useRef(null);
  const [file, setFile] = useState(null);
  const [isDragging, setIsDragging] = useState(false);
  const [isImporting, setIsImporting] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);

  function acceptPickedFile(picked) {
    setResult(null);
    setError(null);
    if (picked && !isCsvFile(picked)) {
      toast.warning(`"${picked.name}" is not a .csv file. Choose a valid CSV file.`, {
        title: "Invalid file type",
      });
      if (inputRef.current) inputRef.current.value = "";
      setFile(null);
      return;
    }
    setFile(picked);
  }

  function handleSelect(event) {
    acceptPickedFile(event.target.files?.[0] ?? null);
  }

  function handleDrop(event) {
    event.preventDefault();
    setIsDragging(false);
    if (isImporting) return;
    acceptPickedFile(event.dataTransfer?.files?.[0] ?? null);
  }

  function handleClearFile() {
    setFile(null);
    setResult(null);
    setError(null);
    if (inputRef.current) inputRef.current.value = "";
  }

  async function handleUpload() {
    if (!file) {
      toast.warning("Choose a CSV file first.", { title: "No file selected" });
      return;
    }
    setIsImporting(true);
    setResult(null);
    setError(null);
    try {
      const response = await upload(file, { replace });
      setResult(response);
      if (response.errors?.length > 0) {
        toast.warning(response.message, { title: successTitle });
      } else {
        toast.success(response.message, { title: successTitle });
      }
      emitOnSuccess({ ok: true }, replace ? ALL_DATA_DOMAINS : invalidateOn);
      setFile(null);
      if (inputRef.current) inputRef.current.value = "";
    } catch (err) {
      setError(err);
      toast.error(safeMessage(err?.message, "Import failed."), { title: "Import failed" });
    } finally {
      setIsImporting(false);
    }
  }

  const rowErrors = getImportRowErrors(result);
  const hiddenErrorCount = Math.max(0, rowErrors.length - MAX_SHOWN_ERRORS);

  return (
    <Panel title={title} description={description}>
      {sampleHref ? (
        <div className="mb-4">
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              const kind = sampleHref.split("/").pop();
              downloadSample(kind).catch(() => {
                window.alert("Could not download the sample file. Please try again.");
              });
            }}
          >
            <Download aria-hidden="true" />
            {sampleLabel}
          </Button>
        </div>
      ) : null}

      <div className="space-y-3">
        <input
          ref={inputRef}
          id={inputId}
          type="file"
          accept=".csv"
          disabled={isImporting}
          onChange={handleSelect}
          className="sr-only"
        />

        <div
          role="button"
          tabIndex={0}
          aria-label={`Upload ${title} file dropzone`}
          onClick={() => {
            if (!isImporting) inputRef.current?.click();
          }}
          onKeyDown={(e) => {
            if ((e.key === "Enter" || e.key === " ") && !isImporting) {
              e.preventDefault();
              inputRef.current?.click();
            }
          }}
          onDragOver={(e) => {
            e.preventDefault();
            if (!isImporting) setIsDragging(true);
          }}
          onDragLeave={() => setIsDragging(false)}
          onDrop={handleDrop}
          className={cn(
            "flex cursor-pointer flex-col items-center justify-center rounded-lg border border-dashed px-4 py-7 text-center transition-colors outline-none focus-visible:ring-2 focus-visible:ring-[#0F172A]/20",
            isDragging
              ? "border-[#0F172A] bg-slate-50"
              : "border-slate-300 bg-slate-50/40 hover:border-slate-400 hover:bg-slate-50",
            isImporting && "pointer-events-none opacity-60"
          )}
        >
          <div className="mb-2.5 flex size-9 items-center justify-center rounded-md border border-slate-200 bg-white text-slate-600">
            <Upload className="size-4" aria-hidden="true" />
          </div>
          <p className="text-sm font-medium text-slate-800">
            Drag and drop your CSV file here, or click to browse
          </p>
          <p className="mt-1 text-xs text-slate-500">Accepted format: .csv</p>
        </div>

        {file ? (
          <div className="flex items-center justify-between gap-3 rounded-md border border-slate-200 bg-slate-50/70 px-3 py-2 text-xs">
            <div className="flex min-w-0 items-center gap-2">
              <FileSpreadsheet className="size-4 shrink-0 text-slate-600" aria-hidden="true" />
              <span className="truncate font-medium text-slate-900">{file.name}</span>
              <span className="shrink-0 text-slate-500">({formatFileSize(file.size)})</span>
            </div>
            <button
              type="button"
              onClick={handleClearFile}
              disabled={isImporting}
              aria-label={`Remove ${file.name}`}
              className="rounded p-1 text-slate-500 hover:bg-slate-200/70 hover:text-slate-900"
            >
              <X className="size-3.5" aria-hidden="true" />
            </button>
          </div>
        ) : null}

        {replaceLabel ? (
          <label
            className={cn(
              "flex items-start gap-3 rounded-md border px-3 py-2.5 text-sm transition",
              replace ? "border-amber-300 bg-amber-50/70" : "border-slate-200"
            )}
          >
            <input
              type="checkbox"
              className="mt-0.5 size-4 accent-[#0F172A]"
              checked={replace}
              onChange={(e) => setReplace(e.target.checked)}
              disabled={isImporting}
            />
            <span>
              <span className="font-medium text-slate-900">{replaceLabel}</span>
              <span className="block text-xs text-slate-600">
                {replace
                  ? replaceHint
                  : "Off: rows are added to what's already there (matching items are kept)."}
              </span>
            </span>
          </label>
        ) : null}

        <div>
          <Button onClick={handleUpload} disabled={!file || isImporting}>
            <Upload aria-hidden="true" />
            {isImporting ? "Uploading…" : replace && replaceLabel ? `Replace with this ${title}` : `Upload ${title}`}
          </Button>
        </div>
      </div>

      {result ? (
        <Alert variant={rowErrors.length > 0 ? "warning" : "success"} className="mt-4">
          <CircleCheck aria-hidden="true" />
          <AlertTitle>{successTitle}</AlertTitle>
          <AlertDescription>
            <p>{safeMessage(result.message, "Import finished.")}</p>
            {rowErrors.length > 0 ? (
              <>
                <p className="mt-2 font-medium">
                  Some rows had problems ({rowErrors.length}):
                </p>
                <ul className="mt-1 list-disc space-y-0.5 pl-5 font-mono text-xs">
                  {rowErrors.slice(0, MAX_SHOWN_ERRORS).map((rowError, index) => (
                    <li key={`${index}-${safeMessage(rowError).slice(0, 80)}`}>
                      {safeMessage(rowError)}
                    </li>
                  ))}
                </ul>
                {hiddenErrorCount > 0 ? (
                  <p className="mt-1 text-xs">…and {hiddenErrorCount} more rows with problems.</p>
                ) : null}
              </>
            ) : null}
          </AlertDescription>
        </Alert>
      ) : null}

      {error ? (
        <Alert variant="destructive" className="mt-4">
          <CircleAlert aria-hidden="true" />
          <AlertTitle>Import failed</AlertTitle>
          <AlertDescription>
            <p>{safeMessage(error.message, "Something went wrong while importing.")}</p>
            {safeMessage(error.fieldErrors?.file, "") ? (
              <p className="mt-1">{safeMessage(error.fieldErrors.file)}</p>
            ) : null}
          </AlertDescription>
        </Alert>
      ) : null}
    </Panel>
  );
}

const SLIDES = [
  { key: "rooms", label: "Rooms CSV" },
  { key: "workload", label: "Workload CSV" },
];

export function ImportPage() {
  const [api, setApi] = useState(null);
  const [current, setCurrent] = useState(0);

  useEffect(() => {
    if (!api) return undefined;
    const onSelect = () => setCurrent(api.selectedScrollSnap());
    api.on("select", onSelect);
    api.on("reInit", onSelect);
    return () => {
      api.off("select", onSelect);
      api.off("reInit", onSelect);
    };
  }, [api]);

  return (
    <Page
      title="Import CSV"
      subtitle="Upload rooms and teaching workload CSV spreadsheets to configure your schedule."
      actions={<ImportInfoDrawer />}
    >
      <div className="mx-auto max-w-[780px] space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="inline-flex rounded-md border border-slate-200 bg-white p-1">
            {SLIDES.map((slide, idx) => (
              <button
                key={slide.key}
                type="button"
                onClick={() => api?.scrollTo(idx)}
                className={cn(
                  "cursor-pointer rounded px-3 py-1 text-xs font-medium transition-colors",
                  current === idx
                    ? "bg-[#0F172A] text-white"
                    : "text-slate-600 hover:text-slate-900"
                )}
              >
                {idx + 1}. {slide.label}
              </button>
            ))}
          </div>
          <span className="text-xs text-slate-500">
            {current + 1} / {SLIDES.length} · {SLIDES[current]?.label}
          </span>
        </div>

        <Carousel setApi={setApi} opts={{ align: "start" }} className="w-full">
          <CarouselContent>
            <CarouselItem>
              <ImportCard
                inputId="rooms-csv"
                title="Rooms CSV"
                description="Theory rooms and laboratory capacities."
                upload={importRoomsCsv}
                replaceLabel="Replace all existing rooms"
                replaceHint="All current rooms (and the current timetable) are removed and replaced by this file. If the file has no valid rows, nothing is deleted."
                successTitle="Rooms import finished"
                sampleHref="/import/sample/rooms"
                sampleLabel="Download sample rooms CSV"
                invalidateOn={ROOMS_DOMAINS}
              />
            </CarouselItem>
            <CarouselItem>
              <ImportCard
                inputId="workload-csv"
                title="Workload CSV"
                description="Teaching assignments, sections, and faculty loads. Lab groups are generated automatically."
                upload={importWorkloadCsv}
                replaceLabel="Replace existing workload"
                replaceHint="Programs, sections, subjects, teachers, assignments and the current timetable are removed and replaced by this file. Rooms are kept. If the file has no valid rows, nothing is deleted."
                successTitle="Workload import finished"
                sampleHref="/import/sample/workload"
                sampleLabel="Download sample workload CSV"
                invalidateOn={IMPORT_WORKLOAD_DOMAINS}
              />
            </CarouselItem>
          </CarouselContent>
        </Carousel>
      </div>
    </Page>
  );
}
