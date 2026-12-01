import { api, downloadFile } from "./client.js";

/**
 * CSV imports. The browser sets the multipart boundary itself — never set
 * Content-Type manually for these calls (see client.js FormData handling).
 *
 * POST /api/import/rooms (field: `file`) →
 *   { ok, message, counts: { created, updated }, errors: ["Row N: …"] }
 * POST /api/import/workload (field: `file`) →
 *   { ok, message, counts: { programs?, enrollments?, … }, errors: [...] }
 * Missing file → 422 { error, field_errors: { file } }.
 * All parsing/validation stays server-side in csv_import.py.
 */
function uploadCsv(path, file, { replace = false } = {}) {
  const form = new FormData();
  form.append("file", file);
  form.append("mode", replace ? "replace" : "merge");
  return api.post(path, form);
}

/** @param {File} file @param {{replace?: boolean}} [opts] replace = delete existing rooms first */
export function importRoomsCsv(file, opts) {
  return uploadCsv("/api/import/rooms", file, opts);
}

/** @param {File} file @param {{replace?: boolean}} [opts] replace = delete existing workload first (rooms kept) */
export function importWorkloadCsv(file, opts) {
  return uploadCsv("/api/import/workload", file, opts);
}

/** Download a sample CSV template (`rooms` or `workload`). */
export function downloadSample(kind) {
  return downloadFile(`/import/sample/${kind}`, { fallbackName: `${kind}_sample.csv` });
}
