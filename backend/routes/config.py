"""Domain routes: config."""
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
from backend.validators import RoomNameError, normalize_room_name

config_bp = Blueprint("config", __name__, url_prefix="/api")
register_blueprint_error_handlers(config_bp)


@config_bp.route("/dashboard", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
def api_dashboard():
    cfg = _get_config()
    return jsonify({
        "session_name": cfg.session_name,
        "counts": {
            "rooms": Room.query.count(),
            "faculty": Faculty.query.count(),
            "programs": Program.query.count(),
            "enrollments": Enrollment.query.count(),
            "sections": Section.query.count(),
            "subjects": Subject.query.count(),
            "assignments": TeachingAssignment.query.count(),
            "scheduled": ScheduledClass.query.count(),
        },
    })


@config_bp.route("/config", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
def api_config():
    return jsonify(_config_json(_get_config()))


@config_bp.route("/rooms", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
def api_rooms():
    rooms = Room.query.order_by(Room.room_type, Room.name).all()
    return jsonify({"rooms": [_room_json(r) for r in rooms]})


@config_bp.route("/config", methods=["POST"])
@require_role("admin")
def api_config_save():
    # Same fields and blank-break-means-0 rule as the Jinja config form.
    data = _data()
    cfg = _get_config()
    cfg.session_name = _require_str(data, "session_name")
    cfg.max_section_size = _required_int(data, "max_section_size")
    cfg.max_lab_group_size = _required_int(data, "max_lab_group_size")
    cfg.working_days = _require_str(data, "working_days")
    cfg.periods = _require_str(data, "periods")
    cfg.break_after_periods = _optional_int(data, "break_after_periods", default=0)
    cfg.max_consecutive_teaching = _required_int(data, "max_consecutive_teaching")
    db.session.commit()
    return jsonify({"ok": True, "message": "Configuration saved.",
                    "config": _config_json(cfg)})


@config_bp.route("/rooms", methods=["POST"])
@require_role("admin", "coordinator")
def api_room_create():
    # Same normalization + duplicate rule/messages as the Jinja rooms form.
    data = _data()
    try:
        name = normalize_room_name(data.get("name", ""))
    except RoomNameError as ex:
        raise ApiError(str(ex), 422, {"name": str(ex)})
    if Room.query.filter_by(name=name).first():
        message = f"Room '{name}' already exists — not adding a duplicate."
        raise ApiError(message, 422, {"name": message})
    r = Room(name=name, room_type=_require_str(data, "room_type"),
             capacity=_required_int(data, "capacity"),
             equipment_count=_optional_int(data, "equipment_count", default=None))
    db.session.add(r)
    db.session.commit()
    return jsonify({"ok": True, "message": f"Room '{r.name}' added.",
                    "room": _room_json(r)}), 201


@config_bp.route("/rooms/<int:room_id>/delete", methods=["POST"])
@require_role("admin", "coordinator")
def api_room_delete(room_id):
    r = Room.query.get(room_id)
    if not r:
        raise ApiError("Room not found.", 404)
    db.session.delete(r)
    db.session.commit()
    return jsonify({"ok": True, "message": "Room deleted."})

