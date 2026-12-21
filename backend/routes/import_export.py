"""Domain routes: import_export."""
from flask import Blueprint, g, jsonify, request
from sqlalchemy import func

from backend import errors as error_contract
from backend.auth import VALID_ROLES, invite_supabase_user, require_role
from backend.helpers import StaleVersionError, parse_uuid_or_none
from backend.models import (
    AdminUser,
    Config,
    Enrollment,
    Faculty,
    LabGroup,
    Program,
    Room,
    ScheduledClass,
    Section,
    SolverRun,
    Subject,
    TeachingAssignment,
    UserProfile,
    db,
)
from backend.routes.common import (
    ApiError,
    TIMETABLE_VIEWS,
    _assignment_json,
    _cell_json,
    _config_json,
    _data,
    _faculty_json,
    _faculty_load_map,
    _get_config,
    _lane_rows_json,
    _optional_int,
    _require_str,
    _required_int,
    _room_json,
    _scheduled_class_json,
    _section_json,
    _view_title_json,
    register_blueprint_error_handlers,
)
from backend import csv_import

import_export_bp = Blueprint("import_export", __name__, url_prefix="/api")
register_blueprint_error_handlers(import_export_bp)


@import_export_bp.route("/import/rooms", methods=["POST"])
@require_role("admin", "coordinator")
def api_import_rooms():
    # Same pipeline and messages as the Jinja rooms import.
    file = request.files.get("file")
    if not file or file.filename == "":
        raise ApiError("Choose a rooms CSV file first.", 422, {"file": "Choose a rooms CSV file first."})
    replace = _replace_mode()
    try:
        removed = _reset_for_replace("rooms") if replace else {}
        counts, errors = csv_import.import_rooms_csv(file, commit=False)
        if replace and not (counts["created"] or counts["updated"]):
            db.session.rollback()
            raise ApiError("No valid rows in this file, so your existing rooms were "
                           "kept. Fix the rows below and upload again.", 422,
                           {"file": "No valid rows."}, details={"row_errors": errors[:50]},
                           failures=[{"code": "IMPORT_ROW", "message": e} for e in errors[:50]])
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    prefix = "Replaced all rooms. " if replace else ""
    return jsonify({"ok": True, "replaced": replace, "removed": removed,
                    "message": f"{prefix}Rooms import: {counts['created']} created, {counts['updated']} updated.",
                    "counts": counts, "errors": errors})


@import_export_bp.route("/import/workload", methods=["POST"])
@require_role("admin", "coordinator")
def api_import_workload():
    # Same pipeline and summary as the Jinja workload import.
    file = request.files.get("file")
    if not file or file.filename == "":
        raise ApiError("Choose a workload CSV file first.", 422,
                       {"file": "Choose a workload CSV file first."})
    cfg = _get_config()
    replace = _replace_mode()
    try:
        removed = _reset_for_replace("workload") if replace else {}
        counts, errors = csv_import.import_workload_csv(file, cfg, commit=False)
        if replace and not counts.get("assignments"):
            db.session.rollback()
            raise ApiError("No valid rows in this file, so your existing data was "
                           "kept. Fix the rows below and upload again.", 422,
                           {"file": "No valid rows."}, details={"row_errors": errors[:50]},
                           failures=[{"code": "IMPORT_ROW", "message": e} for e in errors[:50]])
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    summary = ", ".join(f"{v} {k}" for k, v in counts.items()) or "nothing new"
    prefix = "Replaced previous workload (rooms kept). " if replace else ""
    return jsonify({"ok": True, "replaced": replace, "removed": removed,
                    "message": f"{prefix}Workload import: {summary}.",
                    "counts": counts, "errors": errors})


def _replace_mode():
    """Form/query flag: mode=replace wipes the old data in the same
    transaction as the import (all-or-nothing). Default: merge."""
    mode = (request.form.get("mode") or request.args.get("mode") or "merge").strip().lower()
    if mode not in ("merge", "replace"):
        raise ApiError("mode must be 'merge' or 'replace'.", 422, {"mode": "Invalid mode."})
    return mode == "replace"


def _reset_for_replace(scope):
    from backend.data_reset import ResetBlocked, reset_data
    try:
        return reset_data(scope)
    except ResetBlocked as exc:
        raise ApiError(str(exc), 409, code=error_contract.CONFLICT)

