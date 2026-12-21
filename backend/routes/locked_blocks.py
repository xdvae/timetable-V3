"""Domain routes: locked_blocks."""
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

locked_blocks_bp = Blueprint("locked_blocks", __name__, url_prefix="/api")
register_blueprint_error_handlers(locked_blocks_bp)


@locked_blocks_bp.route("/locked-blocks", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
def api_locked_blocks_list():
    """READ: return existing interdepartment locked blocks.

    ScheduledClass stays the timetable source of truth; each entry carries
    its scheduled_class_id link for auditability.
    """
    from backend.models import LockedBlock
    try:
        blocks = LockedBlock.query.filter_by(kind="interdepartment").order_by(
            LockedBlock.id).all()
    except Exception:
        # Pre-6C database: no locked-block table yet.
        return jsonify({"locked_blocks": []})
    out = []
    try:
        from backend import locked_blocks as lb_svc
        for lb in blocks:
            sc = ScheduledClass.query.filter_by(locked_block_id=lb.id).first()
            out.append(lb_svc.locked_block_json(
                lb, scheduled_class_id=sc.id if sc else None))
    except Exception:
        out = []
    return jsonify({"locked_blocks": out})


@locked_blocks_bp.route("/locked-blocks", methods=["POST"])
@require_role("admin", "coordinator")
def api_locked_block_create():
    """CREATE: validate + atomically persist LockedBlock + ScheduledClass.

    Inputs (JSON or form): assignment_id, day, start_period, length,
    room_id, plus optional department/note (and optional explicit
    faculty_id/subject_id/section_id/lab_group_id overrides, which are
    mismatch-checked against the assignment).
    """
    from backend import locked_blocks as lb_svc
    data = _data()
    assignment_id = _required_int(data, "assignment_id")
    day = _require_str(data, "day")
    start_period = _required_int(data, "start_period")
    length = _required_int(data, "length")
    room_id = _required_int(data, "room_id")
    department = (data.get("department") or "").strip() \
        if isinstance(data.get("department"), str) else data.get("department")
    note = (data.get("note") or "").strip() \
        if isinstance(data.get("note"), str) else data.get("note")
    overrides = {}
    for field in ("faculty_id", "subject_id", "section_id", "lab_group_id"):
        if data.get(field) not in ("", None):
            overrides[field] = _required_int(data, field)
    try:
        lb, sc = lb_svc.create_locked_block(
            db, assignment_id=assignment_id, day=day,
            start_period=start_period, length=length, room_id=room_id,
            department=department or None, note=note or None, **overrides)
    except lb_svc.LockedBlockError as exc:
        payload = exc.to_payload()
        primary = exc.failures[0] if exc.failures else None
        field_errors = None
        if primary and primary.code in ("UNKNOWN_DAY", "PERIOD_OUT_OF_RANGE",
                                        "BLOCK_GEOMETRY", "BREAK_SPAN",
                                        "UNKNOWN_ASSIGNMENT", "UNKNOWN_ROOM",
                                        "ROOM_REQUIRED"):
            field_errors = {"placement": primary.message}
        raise ApiError(payload["error"], 422, field_errors,
                       code=payload["code"], details=payload["details"],
                       failures=payload["failures"])
    return jsonify({"ok": True,
                    "message": f"Locked block created for assignment {lb.assignment_id} "
                               f"on {lb.day} period {lb.start_period} (x{lb.length}).",
                    "locked_block": lb_svc.locked_block_json(lb, scheduled_class_id=sc.id),
                    "scheduled_class": {"id": sc.id, "assignment_id": sc.assignment_id,
                                        "day": sc.day, "start_period": sc.start_period,
                                        "length": sc.length, "room_id": sc.room_id,
                                        "is_locked": True,
                                        "locked_block_id": lb.id}}), 201


@locked_blocks_bp.route("/locked-blocks/<int:bid>/delete", methods=["POST"])
@require_role("admin", "coordinator")
def api_locked_block_delete(bid):
    """DELETE/CANCEL: atomically remove a LockedBlock + its ScheduledClass.

    Removal only frees resources, so it is always permitted once the block
    exists; both rows are removed together (never a dangling class).
    """
    from backend import locked_blocks as lb_svc
    data = _data() if request.is_json else {}
    updated_by = getattr(getattr(g, "current_user", None), "id", None)
    try:
        lb_svc.delete_locked_block(
            db, bid,
            expected_version=data.get("version"),
            updated_by=updated_by)
    except lb_svc.LockedBlockError as exc:
        payload = exc.to_payload()
        raise ApiError(payload["error"], 404 if "does not exist" in payload["error"] else 422,
                       code=payload["code"], details=payload["details"],
                       failures=payload["failures"])
    return jsonify({"ok": True, "message": "Locked block deleted."})

