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


_DAY_ORDER = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_DAY_ALIASES = {d.lower(): d for d in _DAY_ORDER}
_DAY_ALIASES.update({"monday": "Mon", "tuesday": "Tue", "wednesday": "Wed",
                     "thursday": "Thu", "friday": "Fri", "saturday": "Sat",
                     "sunday": "Sun", "tues": "Tue", "thur": "Thu", "thurs": "Thu"})


def _clean_working_days(raw):
    """Accept a list or comma string; return canonical 'Mon,Tue,...' in week order."""
    items = raw if isinstance(raw, list) else str(raw or "").split(",")
    days = set()
    for item in items:
        key = str(item).strip().lower()
        if not key:
            continue
        if key not in _DAY_ALIASES:
            raise ApiError(f"Unknown day '{item}'.", 422, {"working_days": f"Unknown day '{item}'."})
        days.add(_DAY_ALIASES[key])
    if not days:
        raise ApiError("Select at least one working day.", 422,
                       {"working_days": "Select at least one working day."})
    return ",".join(d for d in _DAY_ORDER if d in days)


def _clean_periods(raw):
    """Accept [{start,end}], ["09:00-10:00"], or a 'a|b' string; validate times."""
    import re
    if isinstance(raw, list):
        items = [f"{p.get('start', '')}-{p.get('end', '')}" if isinstance(p, dict) else str(p)
                 for p in raw]
    else:
        items = [p for p in str(raw or "").split("|")]
    items = [i.strip() for i in items if i and i.strip()]
    if not items:
        raise ApiError("Add at least one period.", 422, {"periods": "Add at least one period."})
    if len(items) > 16:
        raise ApiError("At most 16 periods per day.", 422, {"periods": "At most 16 periods per day."})
    out, prev_end = [], None
    for idx, item in enumerate(items, start=1):
        m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", item)
        if not m:
            raise ApiError(f"Period {idx} needs a start and end time.", 422,
                           {"periods": f"Period {idx}: use HH:MM start and end times."})
        h1, m1, h2, m2 = (int(g) for g in m.groups())
        if not (h1 < 24 and h2 < 24 and m1 < 60 and m2 < 60):
            raise ApiError(f"Period {idx} has an invalid time.", 422,
                           {"periods": f"Period {idx} has an invalid time."})
        start, end = h1 * 60 + m1, h2 * 60 + m2
        if end <= start:
            raise ApiError(f"Period {idx} must end after it starts.", 422,
                           {"periods": f"Period {idx} must end after it starts."})
        if prev_end is not None and start < prev_end:
            raise ApiError(f"Period {idx} overlaps the previous one.", 422,
                           {"periods": f"Period {idx} overlaps period {idx - 1}."})
        prev_end = end
        out.append(f"{h1:02d}:{m1:02d}-{h2:02d}:{m2:02d}")
    return "|".join(out)


@config_bp.route("/config", methods=["POST"])
@require_role("admin", "coordinator")
def api_config_save():
    # Same fields and blank-break-means-0 rule as the Jinja config form.
    data = _data()
    cfg = _get_config()
    cfg.session_name = _require_str(data, "session_name")
    cfg.max_section_size = _required_int(data, "max_section_size")
    cfg.max_lab_group_size = _required_int(data, "max_lab_group_size")
    cfg.working_days = _clean_working_days(data.get("working_days"))
    cfg.periods = _clean_periods(data.get("periods"))
    n_periods = len(cfg.period_list())
    if data.get("lunch_mode"):
        mode = str(data.get("lunch_mode")).strip().lower()
    else:  # legacy clients: a break position means a fixed break, blank = none
        mode = "fixed" if _optional_int(data, "break_after_periods", default=0) else "none"
    if mode not in ("flexible", "preferred", "fixed", "none"):
        raise ApiError("Lunch mode must be preferred, flexible, fixed or none.", 422,
                       {"lunch_mode": "Choose preferred, flexible, fixed or none."})
    cfg.lunch_mode = mode
    if mode == "fixed":
        after = _optional_int(data, "break_after_periods", default=0)
        if not after or not (0 < after < n_periods):
            raise ApiError("Choose where the fixed lunch break goes.", 422,
                           {"break_after_periods": f"Pick a position between period 1 and {n_periods}."})
        cfg.break_after_periods = after
    else:
        cfg.break_after_periods = 0
    window = data.get("lunch_window")
    if isinstance(window, str):
        window = [w for w in window.split(",") if w.strip()]
    try:
        window = sorted({int(w) for w in (window or [])})
    except (TypeError, ValueError):
        raise ApiError("Lunch window must be a list of period numbers.", 422,
                       {"lunch_window": "Invalid lunch window."})
    window = [w for w in window if 0 <= w < n_periods]
    if mode in ("flexible", "preferred") and not window:
        raise ApiError("Pick at least one period that can be lunch.", 422,
                       {"lunch_window": "Select at least one lunch period."})
    cfg.lunch_window = ",".join(str(w) for w in window)
    mc = data.get("max_consecutive_teaching")
    if mc in (None, "", 0, "0", False):
        cfg.max_consecutive_teaching = None  # no limit
    else:
        cfg.max_consecutive_teaching = _required_int(data, "max_consecutive_teaching")
        if cfg.max_consecutive_teaching < 1:
            raise ApiError("Max consecutive teaching must be at least 1.", 422,
                           {"max_consecutive_teaching": "Must be 1 or more (or no limit)."})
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



@config_bp.route("/admin/reset-data", methods=["POST"])
@require_role("admin")
def api_reset_data():
    """Danger zone: delete institution data (never settings or accounts).

    Body: {"scope": "all"|"workload"|"rooms"|"timetable", "confirm": "DELETE"}
    """
    from backend.data_reset import SCOPES, ResetBlocked, reset_data
    data = _data()
    scope = (data.get("scope") or "all").strip().lower()
    if scope not in SCOPES:
        raise ApiError(f"scope must be one of: {', '.join(SCOPES)}.", 422,
                       {"scope": "Invalid scope."})
    if (data.get("confirm") or "").strip() != "DELETE":
        raise ApiError("Type DELETE to confirm.", 422, {"confirm": "Type DELETE to confirm."})
    try:
        removed = reset_data(scope)
        db.session.commit()
    except ResetBlocked as exc:
        db.session.rollback()
        raise ApiError(str(exc), 409, code=error_contract.CONFLICT)
    except Exception:
        db.session.rollback()
        raise
    total = sum(removed.values())
    label = {"all": "All data", "workload": "Workload data", "rooms": "Rooms",
             "timetable": "The timetable"}[scope]
    return jsonify({"ok": True, "scope": scope, "removed": removed,
                    "message": f"{label} deleted ({total} records)."})
