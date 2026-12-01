import { api } from "./client.js";

/**
 * @typedef {Object} SystemConfig
 * @property {number} id
 * @property {string} session_name
 * @property {number} max_section_size
 * @property {number} max_lab_group_size
 * @property {string} working_days
 * @property {string} periods
 * @property {number} break_after_periods
 * @property {number} max_consecutive_teaching
 * @property {string[]} days
 * @property {string[]} periods_list
 */

/** @returns {Promise<SystemConfig>} */
export function getConfig() {
  return api.get("/api/config");
}

/**
 * @param {Partial<SystemConfig>} payload
 * @returns {Promise<{ok: boolean, message: string, config: SystemConfig}>}
 */
export function saveConfig(payload) {
  return api.post("/api/config", payload);
}

/**
 * Danger zone: delete institution data. scope: "all" | "workload" | "rooms" | "timetable".
 * Settings and user accounts are never deleted.
 */
export function resetData(scope) {
  return api.post("/api/admin/reset-data", { scope, confirm: "DELETE" });
}
