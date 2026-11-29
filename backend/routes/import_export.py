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
@require_role("admin")
def api_import_rooms():
    # Same pipeline and messages as the Jinja rooms import.
    file = request.files.get("file")
    if not file or file.filename == "":
        raise ApiError("Choose a rooms CSV file first.", 422, {"file": "Choose a rooms CSV file first."})
    counts, errors = csv_import.import_rooms_csv(file)
    return jsonify({"ok": True,
                    "message": f"Rooms import: {counts['created']} created, {counts['updated']} updated.",
                    "counts": counts, "errors": errors})


@import_export_bp.route("/import/workload", methods=["POST"])
@require_role("admin")
def api_import_workload():
    # Same pipeline and summary as the Jinja workload import.
    file = request.files.get("file")
    if not file or file.filename == "":
        raise ApiError("Choose a workload CSV file first.", 422,
                       {"file": "Choose a workload CSV file first."})
    cfg = _get_config()
    counts, errors = csv_import.import_workload_csv(file, cfg)
    summary = ", ".join(f"{v} {k}" for k, v in counts.items()) or "nothing new"
    return jsonify({"ok": True, "message": f"Workload import: {summary}.",
                    "counts": counts, "errors": errors})

