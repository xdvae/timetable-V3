"""
Additive JSON connectivity layer for the React frontend.

Everything in here is NEW and additive: no existing Jinja route, business
rule, scheduler call, import/export logic, or validation is changed by this
module. It only *reads* through the same queries/helpers the Jinja views use
and mirrors the same form-POST rules while returning machine-readable JSON.

Registered from app.py via init_api() (one import + one call at the bottom
of app.py). All routes live under /api/* and reuse the existing Flask-Login
session cookie — no new auth system, no tokens, no CORS.
"""
import uuid

from flask import Blueprint, jsonify, request
from flask_login import login_user, logout_user, login_required, current_user
from sqlalchemy import func

from backend.models import (db, Config, Room, Faculty, Program, Enrollment,
                            Section, LabGroup, Subject, TeachingAssignment,
                            ScheduledClass, AdminUser)
from backend.scheduler import run_scheduler
from backend import export as exp
from backend import csv_import
from backend.validators import (normalize_room_name, RoomNameError,
                                compose_room_name, split_room_name)
from backend import errors as error_contract
from backend import deletion

api_bp = Blueprint("api", __name__, url_prefix="/api")

TIMETABLE_VIEWS = ("section", "faculty", "room")


# ------------------------------------------------------------------ helpers
class ApiError(Exception):
    """Raise inside an API view to return a structured JSON error.

    Phase 6E: optional `code` (stable UPPER_SNAKE), `details` (structured
    conflict context), and `failures` (list of {code, message, details})
    carry the RuleResult contract to administrators without changing the
    shape of pre-6E errors (those fields are omitted when unset).
    """

    def __init__(self, message, status=422, field_errors=None, code=None,
                 details=None, failures=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.field_errors = field_errors
        self.code = code
        self.details = details
        self.failures = failures


@api_bp.errorhandler(ApiError)
def _handle_api_error(err):
    # Phase 6Q: every structured error goes through the unified contract
    # (backend/errors.py). The flat keys stay byte-identical for pre-6Q
    # clients; the contract only adds the "ok": false marker and
    # guarantees a stable code plus sanitized message/details.
    return error_contract.error_response(
        code=err.code, message=err.message, status=err.status,
        details=err.details, field_errors=err.field_errors,
        failures=err.failures)


@api_bp.errorhandler(404)
def _handle_404(err):
    return error_contract.error_response(
        code=error_contract.NOT_FOUND, message="Not found.", status=404)


@api_bp.errorhandler(405)
def _handle_405(err):
    return error_contract.error_response(
        code=error_contract.METHOD_NOT_ALLOWED,
        message="Method not allowed.", status=405)


@api_bp.errorhandler(400)
def _handle_400(err):
    return error_contract.error_response(
        code=error_contract.BAD_REQUEST, message="Bad request.", status=400)


@api_bp.errorhandler(Exception)
def _handle_unexpected(err):
    # Phase 6Q internal-exception safety: unknown exceptions inside /api/*
    # views must never leak tracebacks, SQL/SQLite text, filesystem paths,
    # or secrets. ApiError/404/405/400 keep their specific handlers above
    # (Flask prefers the most specific handler); HTTPExceptions keep their
    # status with a generic message; everything else is a sanitized 500.
    # No request payload or exception text is logged or returned.
    from werkzeug.exceptions import HTTPException
    if isinstance(err, HTTPException):
        status = err.code or 500
        if status == 404:
            return error_contract.error_response(
                code=error_contract.NOT_FOUND,
                message="Not found.", status=404)
        if status == 405:
            return error_contract.error_response(
                code=error_contract.METHOD_NOT_ALLOWED,
                message="Method not allowed.", status=405)
        if status == 400:
            return error_contract.error_response(
                code=error_contract.BAD_REQUEST,
                message="Bad request.", status=400)
        if status == 401:
            return error_contract.error_response(
                code=error_contract.AUTH_REQUIRED,
                message="Authentication required.", status=401)
        return error_contract.error_response(
            code=error_contract.INTERNAL_ERROR,
            message=error_contract.INTERNAL_ERROR_MESSAGE, status=status)
    return error_contract.error_response(
        code=error_contract.INTERNAL_ERROR,
        message=error_contract.INTERNAL_ERROR_MESSAGE, status=500)


def _data():
    """Request payload as a plain dict: JSON body if sent, else form fields."""
    if request.is_json:
        body = request.get_json(silent=True)
        return dict(body) if isinstance(body, dict) else {}
    return request.form.to_dict()


def _require_str(data, field):
    value = (data.get(field) or "")
    if isinstance(value, str):
        value = value.strip()
    if not value:
        raise ApiError("Missing required fields.", 422, {field: "This field is required."})
    return value


def _optional_int(data, field, default=None):
    """Mirror the Jinja forms' blank-means-default numeric handling."""
    raw = data.get(field, "")
    if raw == "" or raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ApiError("Invalid input.", 422, {field: "Must be a whole number."})


def _required_int(data, field):
    raw = data.get(field, "")
    if raw == "" or raw is None:
        raise ApiError("Missing required fields.", 422, {field: "This field is required."})
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ApiError("Invalid input.", 422, {field: "Must be a whole number."})


def _get_config():
    return Config.query.first()


def _run_delete(fn, obj):
    """Run one dependency-aware delete atomically (see backend/deletion.py)."""
    try:
        report = fn(obj)
        db.session.commit()
        return report
    except deletion.DeleteBlocked as exc:
        db.session.rollback()
        raise ApiError(exc.message, 409, code="DELETE_BLOCKED",
                       details=exc.details,
                       failures=[{"code": "DELETE_BLOCKED",
                                  "message": exc.message,
                                  "details": exc.details}])
    except Exception:
        db.session.rollback()
        raise


def _deleted_message(label, report):
    extra = report.summary()
    if not extra:
        return f"{label} deleted."
    msg = f"{label} deleted, along with {extra}."
    if report.counts.get("scheduled_classes"):
        msg += " Regenerate the timetable to fill the gaps."
    return msg


def _faculty_load_map():
    rows = db.session.query(
        TeachingAssignment.faculty_id,
        func.coalesce(func.sum(TeachingAssignment.periods_per_week), 0),
    ).group_by(TeachingAssignment.faculty_id).all()
    return {fid: total for fid, total in rows}


def _room_json(r):
    block, number = split_room_name(r.name)
    return {"id": r.id, "name": r.name, "room_type": r.room_type,
            "capacity": r.capacity, "equipment_count": r.equipment_count,
            "block": block, "number": number}


def _section_json(s):
    """Serialize one Section (same shape as the sections list endpoint,
    including the soft preferred-theory-room id, null when unset)."""
    return {"id": s.id, "name": s.name, "student_count": s.student_count,
            "preferred_theory_room_id": s.preferred_theory_room_id,
            "lab_groups": [{"id": lg.id, "name": lg.name,
                            "student_count": lg.student_count}
                           for lg in LabGroup.query.filter_by(
                               section_id=s.id).all()]}


def _faculty_json(f, load=0):
    return {"id": f.id, "name": f.name, "department": f.department,
            "faculty_type": f.faculty_type, "weekly_max_hours": f.weekly_max_hours,
            "weekly_load": load}


def _config_json(cfg):
    return {"id": cfg.id, "session_name": cfg.session_name,
            "max_section_size": cfg.max_section_size,
            "max_lab_group_size": cfg.max_lab_group_size,
            "working_days": cfg.working_days, "periods": cfg.periods,
            "break_after_periods": cfg.break_after_periods,
            "max_consecutive_teaching": cfg.max_consecutive_teaching,
            "days": cfg.day_list(), "periods_list": cfg.period_list()}


def _cell_json(sc):
    """Structured per-class cell payload: same fields the old Jinja timetable
    view rendered as HTML, without the HTML.

    Phase 6R (additive, read-only): also surfaces fixed/specialization
    state (`is_locked`, `locked_block_id`, `specialization_id`,
    `specialization`) so the read-only timetable cards can badge them.
    Every pre-6R key is unchanged; the editor bulk endpoint
    (`_scheduled_class_json`) resolves specialization identically."""
    a = sc.assignment
    subj = a.subject.name if a.subject else "?"
    fac = a.faculty.name if a.faculty else "?"
    room = sc.room.name if sc.room else "?"
    spec_id = spec_name = None
    if a is not None and getattr(a, "specialization_id", None) is not None:
        spec_id = a.specialization_id
        spec = getattr(a, "specialization", None)
        spec_name = spec.name if spec else f"specialization:{spec_id}"
    return {"assignment_id": sc.assignment_id, "subject": subj, "faculty": fac,
            "group": a.group_label(), "room": room,
            "session_type": a.session_type,
            "kind": "Lab" if a.session_type == "practical" else "Theory",
            "css_class": "cell-practical" if a.session_type == "practical" else "cell-theory",
            "start_period": sc.start_period, "length": sc.length, "day": sc.day,
            "is_locked": bool(getattr(sc, "is_locked", False)),
            "locked_block_id": getattr(sc, "locked_block_id", None),
            "specialization_id": spec_id, "specialization": spec_name}


def _lane_rows_json(classes, days, periods):
    """Reuse export.build_lane_rows (the lane algorithm stays server-side);
    only the cell payload changes from an HTML string to structured data."""
    raw_rows = exp.build_lane_rows(classes, days, periods, _cell_json)
    out = []
    for row in raw_rows:
        lanes = []
        for lane in row["lanes"]:
            cells = []
            for cell in lane:
                if cell.get("empty"):
                    cells.append({"empty": True, "colspan": cell.get("colspan", 1)})
                else:
                    cells.append({"empty": False, "colspan": cell.get("colspan", 1),
                                  "class": cell.get("html")})
            lanes.append(cells)
        out.append({"day": row["day"], "lanes": lanes})
    return out


def _view_title_json(view, obj_id):
    """Same titles as helpers.view_title(), with JSON 404s instead of HTML ones."""
    if view == "section":
        obj = Section.query.get(obj_id)
        if not obj:
            raise ApiError("Section not found.", 404)
        return f"Timetable — {obj.name}"
    if view == "faculty":
        obj = Faculty.query.get(obj_id)
        if not obj:
            raise ApiError("Faculty not found.", 404)
        return f"Timetable — {obj.name}"
    if view == "room":
        obj = Room.query.get(obj_id)
        if not obj:
            raise ApiError("Room not found.", 404)
        return f"Timetable — Room {obj.name}"
    raise ApiError("Invalid view. Use 'section', 'faculty', or 'room'.", 404)


# ------------------------------------------------------------------ session
@api_bp.route("/login", methods=["POST"])
def api_login():
    # Same credential check as the Jinja login; only the representation differs.
    if current_user.is_authenticated:
        return jsonify({"ok": True, "username": current_user.username,
                        "message": "Already signed in."})
    data = _data()
    username = (data.get("username") or "").strip() if isinstance(data.get("username"), str) \
        else data.get("username") or ""
    user = AdminUser.query.filter_by(username=username).first()
    if user and user.check_password(data.get("password", "")):
        login_user(user)
        next_page = request.args.get("next")
        # Literal React dashboard path: api_login must not depend on the
        # Jinja dashboard endpoint (retired in Phase 5B). "/" is both the
        # Flask dashboard URL and the React dashboard route.
        return jsonify({"ok": True, "username": user.username,
                        "redirect": next_page or "/"})
    # Phase 6Q: machine-readable code so the frontend can distinguish
    # bad credentials from other 401s (message unchanged).
    return error_contract.error_response(
        code=error_contract.INVALID_CREDENTIALS,
        message="Incorrect username or password.", status=401)


@api_bp.route("/logout", methods=["POST"])
@login_required
def api_logout():
    logout_user()
    return jsonify({"ok": True, "message": "Logged out."})


@api_bp.route("/me", methods=["GET"])
@login_required
def api_me():
    return jsonify({"username": current_user.username})


@api_bp.route("/change-password", methods=["POST"])
@login_required
def api_change_password():
    # Same three checks and messages as the Jinja change-password form.
    data = _data()
    current = data.get("current_password", "")
    new = data.get("new_password", "")
    confirm = data.get("confirm_password", "")
    if not current_user.check_password(current):
        raise ApiError("Current password is incorrect.", 422,
                       {"current_password": "Current password is incorrect."})
    if len(new) < 8:
        raise ApiError("New password must be at least 8 characters.", 422,
                       {"new_password": "New password must be at least 8 characters."})
    if new != confirm:
        raise ApiError("New password and confirmation don't match.", 422,
                       {"confirm_password": "New password and confirmation don't match."})
    current_user.set_password(new)
    db.session.commit()
    return jsonify({"ok": True, "message": "Password changed."})


# ------------------------------------------------------------------- reads
@api_bp.route("/dashboard", methods=["GET"])
@login_required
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


@api_bp.route("/config", methods=["GET"])
@login_required
def api_config():
    return jsonify(_config_json(_get_config()))


@api_bp.route("/rooms", methods=["GET"])
@login_required
def api_rooms():
    rooms = Room.query.order_by(Room.room_type, Room.name).all()
    return jsonify({"rooms": [_room_json(r) for r in rooms]})


@api_bp.route("/faculty", methods=["GET"])
@login_required
def api_faculty():
    faculty = Faculty.query.order_by(Faculty.name).all()
    loads = _faculty_load_map()
    return jsonify({"faculty": [_faculty_json(f, loads.get(f.id, 0)) for f in faculty]})


@api_bp.route("/faculty/<int:fid>/availability", methods=["GET"])
@login_required
def api_faculty_availability(fid):
    f = Faculty.query.get(fid)
    if not f:
        raise ApiError("Faculty not found.", 404)
    cfg = _get_config()
    return jsonify({"faculty": {"id": f.id, "name": f.name},
                    "days": cfg.day_list(), "periods": cfg.period_list(),
                    "unavailable": sorted(f.unavailable_set())})


@api_bp.route("/programs", methods=["GET"])
@login_required
def api_programs():
    programs = Program.query.order_by(Program.name).all()
    return jsonify({"programs": [{"id": p.id, "name": p.name,
                                  "department": p.department} for p in programs]})


@api_bp.route("/enrollments", methods=["GET"])
@login_required
def api_enrollments():
    enrollments = Enrollment.query.all()
    programs = Program.query.order_by(Program.name).all()
    return jsonify({
        "enrollments": [{"id": e.id, "program_id": e.program_id,
                         "program_name": e.program.name if e.program else "?",
                         "year_label": e.year_label,
                         "total_students": e.total_students} for e in enrollments],
        "programs": [{"id": p.id, "name": p.name} for p in programs],
    })


@api_bp.route("/enrollments/<int:eid>/sections", methods=["GET"])
@login_required
def api_sections(eid):
    e = Enrollment.query.get(eid)
    if not e:
        raise ApiError("Enrollment not found.", 404)
    sections = Section.query.filter_by(enrollment_id=eid).all()
    return jsonify({
        "enrollment": {"id": e.id,
                       "program_name": e.program.name if e.program else "?",
                       "year_label": e.year_label, "total_students": e.total_students},
        "sections": [_section_json(s) for s in sections],
    })


@api_bp.route("/sections/<int:sid>/preferred-room", methods=["POST"])
@login_required
def api_section_preferred_room(sid):
    """SET/CLEAR a section's preferred theory room (soft preference only).

    Payload: {room_id} — an int room id, or null/blank to clear. Only
    room existence is validated (404 UNKNOWN_ROOM); type/capacity/
    occupancy stay scheduling-time concerns, so a lab or small room is
    accepted with a warning, never rejected. Never touches the
    timetable: only future generations observe the change.
    """
    data = _data()
    if "room_id" not in data:
        raise ApiError("Missing required fields.", 422,
                       {"room_id": "This field is required."})
    raw = data.get("room_id")
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        room_id = None  # clear the preference
    else:
        try:
            room_id = int(raw)
        except (TypeError, ValueError):
            raise ApiError("Invalid input.", 422,
                           {"room_id": "Must be a whole number or null."})
    s = Section.query.get(sid)
    if not s:
        raise ApiError("Section not found.", 404, None,
                       code="UNKNOWN_SECTION",
                       details={"section_id": sid},
                       failures=[{"code": "UNKNOWN_SECTION",
                                  "message": f"Section {sid} does not exist.",
                                  "details": {"section_id": sid}}])
    warning = None
    if room_id is not None:
        r = Room.query.get(room_id)
        if not r:
            raise ApiError("Room not found.", 404, None,
                           code="UNKNOWN_ROOM",
                           details={"room_id": room_id,
                                    "section_id": sid},
                           failures=[{"code": "UNKNOWN_ROOM",
                                      "message": f"Room {room_id} does not "
                                                 f"exist.",
                                      "details": {"room_id": room_id,
                                                  "section_id": sid}}])
        if r.room_type != "theory":
            warning = {"message": f"Room '{r.name}' is a {r.room_type} "
                                  f"room; the preference applies to theory "
                                  f"classes and may rarely apply.",
                       "room_id": r.id, "room_type": r.room_type,
                       "section_id": s.id}
    try:
        s.preferred_theory_room_id = room_id
        db.session.flush()
        db.session.commit()
        db.session.refresh(s)
    except Exception as exc:  # noqa: BLE001 — rollback must cover any DB error
        db.session.rollback()
        # Phase 6Q: raw DB exception text must never reach the client
        # (it can contain SQL/constraint fragments); the atomic rollback
        # guarantee is unchanged.
        raise ApiError("Could not save preferred room.", 422)
    if room_id is None:
        message = f"Preferred room cleared for section '{s.name}'."
    else:
        message = (f"Preferred theory room for section '{s.name}' set to "
                   f"room {room_id}. Future timetables will prefer it; the "
                   f"current timetable is unchanged.")
    return jsonify({"ok": True, "message": message,
                    "section": _section_json(s), "warning": warning})


@api_bp.route("/subjects", methods=["GET"])
@login_required
def api_subjects():
    subjects = Subject.query.all()
    enrollments = Enrollment.query.all()
    return jsonify({
        "subjects": [{"id": s.id, "code": s.code, "name": s.name,
                      "enrollment_id": s.enrollment_id,
                      "program_name": s.enrollment.program.name if s.enrollment and s.enrollment.program else "?",
                      "year_label": s.enrollment.year_label if s.enrollment else "?",
                      "credits": s.credits,
                      "theory_hours_per_week": s.theory_hours_per_week,
                      "practical_hours_per_week": s.practical_hours_per_week,
                      "practical_block_length": s.practical_block_length}
                     for s in subjects],
        "enrollments": [{"id": e.id,
                         "program_name": e.program.name if e.program else "?",
                         "year_label": e.year_label} for e in enrollments],
    })


@api_bp.route("/assignments", methods=["GET"])
@login_required
def api_assignments():
    assignments = TeachingAssignment.query.all()
    faculty = Faculty.query.order_by(Faculty.name).all()
    subjects = Subject.query.all()
    sections = Section.query.all()
    lab_groups = LabGroup.query.all()
    loads = _faculty_load_map()
    return jsonify({
        "assignments": [{"id": a.id, "faculty_id": a.faculty_id,
                         "faculty_name": a.faculty.name if a.faculty else "?",
                         "subject_id": a.subject_id,
                         "subject_name": a.subject.name if a.subject else "?",
                         "session_type": a.session_type,
                         "section_id": a.section_id, "lab_group_id": a.lab_group_id,
                         "group": a.group_label(),
                         "periods_per_week": a.periods_per_week,
                         "block_length": a.block_length} for a in assignments],
        "faculty": [_faculty_json(f, loads.get(f.id, 0)) for f in faculty],
        # Same conceptual shape as the Jinja template's subjects_json.
        "subjects": [{"id": s.id, "name": s.name, "code": s.code,
                      "enrollment_id": s.enrollment_id,
                      "program_name": s.enrollment.program.name if s.enrollment and s.enrollment.program else "?",
                      "year_label": s.enrollment.year_label if s.enrollment else "?",
                      "theory_hours_per_week": s.theory_hours_per_week,
                      "practical_hours_per_week": s.practical_hours_per_week,
                      "practical_block_length": s.practical_block_length}
                     for s in subjects],
        "sections": [{"id": s.id, "name": s.name,
                       "enrollment_id": s.enrollment_id,
                       "student_count": s.student_count,
                       "preferred_theory_room_id":
                           s.preferred_theory_room_id} for s in sections],
        "lab_groups": [{"id": lg.id, "name": lg.name,
                        "section_id": lg.section_id,
                        "student_count": lg.student_count} for lg in lab_groups],
        "faculty_load": loads,
        "subjects_json": {s.id: {"theory": s.theory_hours_per_week,
                                 "practical": s.practical_hours_per_week,
                                 "block": s.practical_block_length or 2}
                          for s in subjects},
    })


@api_bp.route("/overview", methods=["GET"])
@login_required
def api_overview():
    enrollments = Enrollment.query.all()
    faculty = Faculty.query.order_by(Faculty.name).all()
    loads = _faculty_load_map()
    return jsonify({
        "enrollments": [{
            "id": e.id,
            "program_name": e.program.name if e.program else "?",
            "year_label": e.year_label, "total_students": e.total_students,
            "sections": [{
                "id": s.id, "name": s.name, "student_count": s.student_count,
                "preferred_theory_room_id": s.preferred_theory_room_id,
                "lab_groups": [{"id": lg.id, "name": lg.name,
                                 "student_count": lg.student_count}
                               for lg in LabGroup.query.filter_by(section_id=s.id).all()],
            } for s in Section.query.filter_by(enrollment_id=e.id).all()],
        } for e in enrollments],
        "faculty": [{
            "id": f.id, "name": f.name, "faculty_type": f.faculty_type,
            "weekly_max_hours": f.weekly_max_hours,
            "weekly_load": loads.get(f.id, 0),
            "assignments": [{
                "id": a.id,
                "subject_name": a.subject.name if a.subject else "?",
                "group": a.group_label(), "session_type": a.session_type,
                "periods_per_week": a.periods_per_week,
            } for a in TeachingAssignment.query.filter_by(faculty_id=f.id).all()],
        } for f in faculty],
    })


@api_bp.route("/timetable", methods=["GET"])
@login_required
def api_timetable_home():
    return jsonify({
        "sections": [{"id": s.id, "name": s.name} for s in Section.query.all()],
        "faculty": [{"id": f.id, "name": f.name}
                    for f in Faculty.query.order_by(Faculty.name).all()],
        "rooms": [{"id": r.id, "name": r.name} for r in Room.query.order_by(Room.name).all()],
        "has_schedule": ScheduledClass.query.count() > 0,
    })


@api_bp.route("/timetable/<view>/<int:obj_id>", methods=["GET"])
@login_required
def api_timetable_view(view, obj_id):
    # Reuse the shared timetable query helper so filtering semantics are identical.
    from backend.helpers import get_view_classes
    title = _view_title_json(view, obj_id)
    cfg = _get_config()
    days, periods = cfg.day_list(), cfg.period_list()
    classes = get_view_classes(view, obj_id)
    extra = None
    if view == "faculty":
        total = db.session.query(
            func.coalesce(func.sum(TeachingAssignment.periods_per_week), 0)
        ).filter_by(faculty_id=obj_id).scalar()
        fac = Faculty.query.get(obj_id)
        extra = f"Weekly teaching load: {total} hrs" + (
            f" (max {fac.weekly_max_hours} hrs)" if fac.weekly_max_hours else "")
    return jsonify({"title": title, "view": view, "obj_id": obj_id,
                    "days": days, "periods": periods, "extra": extra,
                    "day_rows": _lane_rows_json(classes, days, periods)})


@api_bp.route("/timetable/free", methods=["GET"])
@login_required
def api_free_faculty():
    cfg = _get_config()
    days, periods = cfg.day_list(), cfg.period_list()
    faculty = Faculty.query.order_by(Faculty.name).all()
    selected_day = request.args.get("day", days[0] if days else None)
    has_schedule = ScheduledClass.query.count() > 0
    # Same busy-cell semantics as the Jinja view: one label per busy
    # (faculty, period), blocks expanded over the periods they cover.
    busy = []
    rows = ScheduledClass.query.join(TeachingAssignment).filter(
        ScheduledClass.day == selected_day).all()
    for sc in rows:
        a = sc.assignment
        room_name = sc.room.name if sc.room else "?"
        label = f"{a.subject.name} · {a.group_label()} · Room {room_name}"
        for p in range(sc.start_period, sc.start_period + sc.length):
            busy.append({"faculty_id": a.faculty_id, "period": p, "label": label})
    payload = {"days": days, "periods": periods,
               "faculty": [{"id": f.id, "name": f.name} for f in faculty],
               "selected_day": selected_day, "busy": busy,
               "break_after": cfg.break_after_periods,
               "has_schedule": has_schedule}
    if not has_schedule:
        payload["warning"] = ("No timetable has been generated yet — everyone will show "
                              "as free. Generate one first.")
    return jsonify(payload)


# ------------------------------------------------------------------ writes
@api_bp.route("/config", methods=["POST"])
@login_required
def api_config_save():
    # Same fields and blank-break-means-0 rule as the Jinja config form.
    data = _data()
    cfg = _get_config()
    session_name = _require_str(data, "session_name")
    max_section_size = _required_int(data, "max_section_size")
    max_lab_group_size = _required_int(data, "max_lab_group_size")
    working_days_raw = _require_str(data, "working_days")
    periods_raw = _require_str(data, "periods")
    break_after = _optional_int(data, "break_after_periods", default=0)
    max_consecutive = _required_int(data, "max_consecutive_teaching")

    errors = {}
    if max_section_size < 1:
        errors["max_section_size"] = "Must be at least 1."
    if max_lab_group_size < 1:
        errors["max_lab_group_size"] = "Must be at least 1."
    days = [d.strip() for d in working_days_raw.split(",") if d.strip()]
    if not days:
        errors["working_days"] = "Enter at least one working day."
    elif len(set(d.lower() for d in days)) != len(days):
        errors["working_days"] = "Each working day may appear only once."
    elif any(len(d) > 10 for d in days):
        errors["working_days"] = "Use short day names (10 characters max), e.g. Mon."
    periods = [p.strip() for p in periods_raw.split("|") if p.strip()]
    if not periods:
        errors["periods"] = "Enter at least one period."
    if break_after is None or break_after < 0:
        errors["break_after_periods"] = "Can't be negative (0 means no break)."
    elif periods and break_after > len(periods):
        errors["break_after_periods"] = (
            f"There are only {len(periods)} periods; the break must come "
            f"after period 0-{len(periods)} (0 means no break).")
    if max_consecutive < 0:
        errors["max_consecutive_teaching"] = "Can't be negative (0 means no limit)."
    if errors:
        raise ApiError("Some settings are not valid.", 422, errors)

    structure_changed = (cfg.day_list() != days
                         or len(cfg.period_list()) != len(periods)
                         or (cfg.break_after_periods or 0) != break_after
                         or cfg.max_consecutive_teaching != max_consecutive)
    cfg.session_name = session_name
    cfg.max_section_size = max_section_size
    cfg.max_lab_group_size = max_lab_group_size
    cfg.working_days = ",".join(days)
    cfg.periods = "|".join(periods)
    cfg.break_after_periods = break_after
    cfg.max_consecutive_teaching = max_consecutive
    db.session.commit()
    message = "Configuration saved."
    if structure_changed and ScheduledClass.query.count() > 0:
        message += (" Days, periods or break rules changed — generate the "
                    "timetable again so it follows the new settings.")
    return jsonify({"ok": True, "message": message,
                    "config": _config_json(cfg)})


@api_bp.route("/rooms", methods=["POST"])
@login_required
def api_room_create():
    # Same normalization + duplicate rule/messages as the Jinja rooms form.
    data = _data()
    if "number" in data or "block" in data:
        # Block (A-Z, optional) + digits-only room number from the form.
        try:
            name = compose_room_name(data.get("block"), data.get("number"))
        except RoomNameError as ex:
            field = getattr(ex, "field", "number")
            raise ApiError(str(ex), 422, {field: str(ex)})
    else:
        try:
            name = normalize_room_name(data.get("name", ""))
        except RoomNameError as ex:
            raise ApiError(str(ex), 422, {"name": str(ex)})
    if Room.query.filter_by(name=name).first():
        block, number = split_room_name(name)
        shown = f"Block {block}, room {number}" if block else f"Room {number}"
        message = f"{shown} already exists — not adding a duplicate."
        raise ApiError(message, 422, {"number": message, "name": message})
    room_type = _require_str(data, "room_type").lower()
    if room_type not in ("theory", "lab"):
        raise ApiError("Invalid input.", 422,
                       {"room_type": "Choose Theory Room or Lab."})
    capacity = _required_int(data, "capacity")
    if capacity < 1:
        raise ApiError("Invalid input.", 422,
                       {"capacity": "Capacity must be at least 1."})
    equipment_count = _optional_int(data, "equipment_count", default=None)
    if equipment_count is not None and equipment_count < 0:
        raise ApiError("Invalid input.", 422,
                       {"equipment_count": "Can't be negative."})
    r = Room(name=name, room_type=room_type, capacity=capacity,
             equipment_count=equipment_count)
    db.session.add(r)
    db.session.commit()
    return jsonify({"ok": True, "message": f"Room '{r.name}' added.",
                    "room": _room_json(r)}), 201


@api_bp.route("/rooms/<int:room_id>/delete", methods=["POST"])
@login_required
def api_room_delete(room_id):
    r = Room.query.get(room_id)
    if not r:
        raise ApiError("Room not found.", 404)
    name = r.name
    report = _run_delete(deletion.delete_room, r)
    return jsonify({"ok": True,
                    "message": _deleted_message(f"Room '{name}'", report),
                    "removed": report.counts})


@api_bp.route("/faculty", methods=["POST"])
@login_required
def api_faculty_create():
    data = _data()
    faculty_type = (data.get("faculty_type", "") or "regular").strip().lower()
    if faculty_type not in ("regular", "inter-department", "visiting"):
        raise ApiError("Invalid input.", 422,
                       {"faculty_type": "Choose Regular, Inter-department or Visiting."})
    weekly_max_hours = _optional_int(data, "weekly_max_hours", default=24)
    if weekly_max_hours is not None and weekly_max_hours < 0:
        raise ApiError("Invalid input.", 422,
                       {"weekly_max_hours": "Can't be negative."})
    f = Faculty(name=_require_str(data, "name"),
                department=(data.get("department", "") or "").strip(),
                faculty_type=faculty_type,
                weekly_max_hours=weekly_max_hours)
    db.session.add(f)
    db.session.commit()
    return jsonify({"ok": True, "message": f"Faculty '{f.name}' added.",
                    "faculty": _faculty_json(f, 0)}), 201


@api_bp.route("/faculty/<int:fid>/delete", methods=["POST"])
@login_required
def api_faculty_delete(fid):
    f = Faculty.query.get(fid)
    if not f:
        raise ApiError("Faculty not found.", 404)
    name = f.name
    report = _run_delete(deletion.delete_faculty, f)
    return jsonify({"ok": True,
                    "message": _deleted_message(f"Faculty '{name}'", report),
                    "removed": report.counts})


@api_bp.route("/faculty/<int:fid>/availability", methods=["POST"])
@login_required
def api_faculty_availability_save(fid):
    f = Faculty.query.get(fid)
    if not f:
        raise ApiError("Faculty not found.", 404)
    if request.is_json:
        body = request.get_json(silent=True) or {}
        selected = body.get("unavailable", []) or []
    else:
        selected = request.form.getlist("unavailable")
    f.unavailable_slots = ",".join(selected)
    db.session.commit()
    return jsonify({"ok": True, "message": f"Availability updated for {f.name}.",
                    "unavailable": sorted(f.unavailable_set())})


# -------------------------------------- faculty preferences (6J)
# Thin soft-preference administration: every rule lives in
# backend/faculty_preferences.py. Routes only parse the faculty scope,
# call the domain service, and map PreferenceError onto the ApiError
# envelope (code/details/failures preserved verbatim). Preference
# changes mutate only faculty_preference rows — never the timetable, so
# the current schedule is unchanged and only future generations observe
# them (every success message says so explicitly).
def _preference_api_error(exc):
    """Map PreferenceError onto the structured ApiError envelope."""
    payload = exc.to_payload()
    # 404 is reserved for missing faculty/preference; every failed
    # preference validation is a 422.
    status = 404 if payload["code"] in ("UNKNOWN_FACULTY",
                                        "UNKNOWN_PREFERENCE") else 422
    primary = exc.failures[0] if exc.failures else None
    field_errors = None
    if primary and primary["code"] in ("PREF_INVALID_KIND",
                                       "PREF_INVALID_DAYS",
                                       "PREF_INVALID_PERIOD",
                                       "PREF_INVALID_WEIGHT",
                                       "PREF_HARD_UNSUPPORTED"):
        field_errors = {"preference": primary["message"]}
    raise ApiError(payload["error"], status, field_errors,
                   code=payload["code"], details=payload["details"],
                   failures=payload["failures"])


@api_bp.route("/faculty/<int:fid>/preferences", methods=["GET"])
@login_required
def api_faculty_preferences_list(fid):
    """READ: one faculty's soft scheduling preferences plus config context.

    Returns the faculty identity, working days/periods (so the UI can
    render day/period pickers without a second round-trip), and the
    authoritative preference list. Pre-6C databases without the table
    read as an empty list.
    """
    from backend import faculty_preferences as fp_svc
    try:
        rows = fp_svc.list_for_faculty(db, fid)
    except fp_svc.PreferenceError as exc:
        _preference_api_error(exc)
    try:
        prefs = [fp_svc.preference_json(r) for r in rows]
    except Exception:
        # Pre-6C database: no faculty_preference table yet.
        prefs = []
    f = Faculty.query.get(fid)
    cfg = _get_config()
    return jsonify({"faculty": {"id": f.id, "name": f.name},
                    "days": cfg.day_list(),
                    "periods": cfg.period_list(),
                    "num_periods": len(cfg.period_list()),
                    "preferences": prefs})


@api_bp.route("/faculty/<int:fid>/preferences", methods=["POST"])
@login_required
def api_faculty_preference_create(fid):
    """CREATE: {kind, days?, start_period?, end_period?, weight?,
    enabled?}.

    Only TIME_WINDOW and DAY_OFF_PREFERENCE may be configured;
    SUBJECT_AFFINITY is recognized but rejected as unsupported, hard
    preferences are rejected (soft-only). Never touches the timetable.
    """
    from backend import faculty_preferences as fp_svc
    data = _data()
    try:
        row = fp_svc.create_preference(db, fid, data)
    except fp_svc.PreferenceError as exc:
        _preference_api_error(exc)
    return jsonify({"ok": True,
                    "message": f"Preference saved for faculty "
                               f"'{row.faculty.name if row.faculty else fid}'. "
                               f"Future timetable generations will consider "
                               f"it; the current timetable is unchanged.",
                    "preference": fp_svc.preference_json(row)}), 201


@api_bp.route("/faculty/preferences/<int:pid>", methods=["POST"])
@login_required
def api_faculty_preference_update(pid):
    """UPDATE: partial fields merged over the stored row, re-validated.

    Accepts any subset of {kind, days, start_period, end_period,
    weight, enabled} (explicit null clears a period bound, allowing a
    kind change). Never touches the timetable.
    """
    from backend import faculty_preferences as fp_svc
    data = _data()
    try:
        row = fp_svc.update_preference(db, pid, data)
    except fp_svc.PreferenceError as exc:
        _preference_api_error(exc)
    return jsonify({"ok": True,
                    "message": "Preference updated. Future timetable "
                               "generations will consider it; the current "
                               "timetable is unchanged.",
                    "preference": fp_svc.preference_json(row)})


@api_bp.route("/faculty/preferences/<int:pid>/delete", methods=["POST"])
@login_required
def api_faculty_preference_delete(pid):
    """DELETE: remove one preference row. Never touches the timetable."""
    from backend import faculty_preferences as fp_svc
    try:
        fp_svc.delete_preference(db, pid)
    except fp_svc.PreferenceError as exc:
        _preference_api_error(exc)
    return jsonify({"ok": True, "message": "Preference deleted. Future "
                                           "timetable generations will no "
                                           "longer consider it; the current "
                                           "timetable is unchanged."})


@api_bp.route("/programs", methods=["POST"])
@login_required
def api_program_create():
    data = _data()
    p = Program(name=_require_str(data, "name"),
                department=data.get("department", ""))
    db.session.add(p)
    db.session.commit()
    return jsonify({"ok": True, "message": f"Program '{p.name}' added.",
                    "program": {"id": p.id, "name": p.name,
                                "department": p.department}}), 201


@api_bp.route("/programs/<int:pid>/delete", methods=["POST"])
@login_required
def api_program_delete(pid):
    p = Program.query.get(pid)
    if not p:
        raise ApiError("Program not found.", 404)
    name = p.name
    report = _run_delete(deletion.delete_program, p)
    return jsonify({"ok": True,
                    "message": _deleted_message(f"Program '{name}'", report),
                    "removed": report.counts})


@api_bp.route("/enrollments", methods=["POST"])
@login_required
def api_enrollment_create():
    # Same auto-generation as the Jinja enrollments form (sections split
    # evenly, letters A.., lab groups per section). Reuses helpers.split_evenly.
    from backend.helpers import split_evenly, letters
    data = _data()
    cfg = _get_config()
    program_id = _required_int(data, "program_id")
    year_label = _require_str(data, "year_label")
    total_students = _required_int(data, "total_students")
    if total_students < 1:
        raise ApiError("Invalid input.", 422,
                       {"total_students": "Must be at least 1."})
    if Program.query.get(program_id) is None:
        raise ApiError("Program not found.", 404,
                       {"program_id": "This program no longer exists."})

    e = Enrollment(program_id=program_id, year_label=year_label,
                   total_students=total_students)
    db.session.add(e)
    db.session.flush()

    import math
    max_sec = cfg.max_section_size
    n_sections = max(1, math.ceil(total_students / max_sec))
    sizes = split_evenly(total_students, n_sections)
    prog = Program.query.get(program_id)
    base_name = f"{prog.name}-{year_label}".replace(" ", "") if prog else year_label
    created_sections = []
    for size, letter in zip(sizes, letters()):
        sec = Section(enrollment_id=e.id, name=f"{base_name}-{letter}",
                      student_count=size)
        db.session.add(sec)
        created_sections.append(sec)
    db.session.flush()

    max_lab = cfg.max_lab_group_size
    for sec in created_sections:
        n_groups = max(1, math.ceil(sec.student_count / max_lab))
        gsizes = split_evenly(sec.student_count, n_groups)
        for i, gsize in enumerate(gsizes, start=1):
            db.session.add(LabGroup(section_id=sec.id, name=f"{sec.name}-G{i}",
                                    student_count=gsize))
    db.session.commit()
    return jsonify({
        "ok": True,
        "message": f"Enrollment added: {n_sections} section(s) auto-generated.",
        "enrollment": {"id": e.id, "program_id": e.program_id,
                       "year_label": e.year_label,
                       "total_students": e.total_students},
        "sections": [{"id": s.id, "name": s.name,
                       "student_count": s.student_count,
                       "preferred_theory_room_id":
                           s.preferred_theory_room_id}
                      for s in created_sections],
    }), 201


@api_bp.route("/enrollments/<int:eid>/delete", methods=["POST"])
@login_required
def api_enrollment_delete(eid):
    e = Enrollment.query.get(eid)
    if not e:
        raise ApiError("Enrollment not found.", 404)
    label = f"Enrollment '{e.program.name if e.program else '?'} {e.year_label}'"
    report = _run_delete(deletion.delete_enrollment, e)
    return jsonify({"ok": True,
                    "message": _deleted_message(label, report),
                    "removed": report.counts})


@api_bp.route("/subjects", methods=["POST"])
@login_required
def api_subject_create():
    # Same blank-means-None numeric handling as the Jinja subjects form.
    data = _data()
    credits_raw = data.get("credits", "")
    try:
        credits = int(credits_raw or 0) or None
    except (TypeError, ValueError):
        raise ApiError("Invalid input.", 422, {"credits": "Must be a whole number."})
    enrollment_id = _required_int(data, "enrollment_id")
    if Enrollment.query.get(enrollment_id) is None:
        raise ApiError("Enrollment not found.", 404,
                       {"enrollment_id": "This class/year no longer exists."})
    for field in ("theory_hours_per_week", "practical_hours_per_week"):
        value = _optional_int(data, field)
        if value is not None and value < 0:
            raise ApiError("Invalid input.", 422, {field: "Can't be negative."})
    block = _optional_int(data, "practical_block_length", default=2)
    if block is not None and block < 1:
        raise ApiError("Invalid input.", 422,
                       {"practical_block_length": "Must be at least 1."})
    s = Subject(code=(data.get("code", "") or "").strip(),
                name=_require_str(data, "name"),
                enrollment_id=enrollment_id,
                credits=credits,
                theory_hours_per_week=_optional_int(data, "theory_hours_per_week"),
                practical_hours_per_week=_optional_int(data, "practical_hours_per_week"),
                practical_block_length=_optional_int(data, "practical_block_length", default=2))
    db.session.add(s)
    db.session.commit()
    return jsonify({"ok": True, "message": f"Subject '{s.name}' added.",
                    "subject": {"id": s.id, "code": s.code, "name": s.name}}), 201


@api_bp.route("/subjects/<int:sid>/delete", methods=["POST"])
@login_required
def api_subject_delete(sid):
    s = Subject.query.get(sid)
    if not s:
        raise ApiError("Subject not found.", 404)
    name = s.name
    report = _run_delete(deletion.delete_subject, s)
    return jsonify({"ok": True,
                    "message": _deleted_message(f"Subject '{name}'", report),
                    "removed": report.counts})


@api_bp.route("/assignments", methods=["POST"])
@login_required
def api_assignment_create():
    # Same block-length rule, load accounting, and messages as the Jinja form.
    # Phase 6F: when specialization_id is provided, the assignment teaches
    # one specialization (cross-section group); section/lab stay NULL and
    # the subject must belong to the specialization's enrollment/cohort.
    data = _data()
    session_type = _session_type_field(data)
    faculty_id = _required_int(data, "faculty_id")
    periods_per_week, block_length = _hours_fields(data)

    fac = Faculty.query.get(faculty_id)
    if not fac:
        raise ApiError("Faculty not found.", 404)
    prior_total = db.session.query(
        func.coalesce(func.sum(TeachingAssignment.periods_per_week), 0)
    ).filter_by(faculty_id=faculty_id).scalar()

    spec_raw = data.get("specialization_id", "")
    if spec_raw not in ("", None):
        try:
            spec_id = int(spec_raw)
        except (TypeError, ValueError):
            raise ApiError("Invalid input.", 422,
                           {"specialization_id": "Must be a whole number."})
        from backend.models import Specialization, Subject
        spec = Specialization.query.get(spec_id)
        if not spec:
            raise ApiError("Specialization not found.", 404)
        subject_id = _required_int(data, "subject_id")
        subj = Subject.query.get(subject_id)
        if not subj:
            raise ApiError("Subject not found.", 404)
        if subj.enrollment_id != spec.enrollment_id:
            raise ApiError(
                f"Subject enrollment does not match specialization cohort.",
                422, None, code="SPECIALIZATION_ENROLLMENT",
                details={"specialization_id": spec.id,
                         "specialization_enrollment_id": spec.enrollment_id,
                         "subject_id": subj.id,
                         "subject_enrollment_id": subj.enrollment_id},
                failures=[{"code": "SPECIALIZATION_ENROLLMENT",
                           "message": "Subject enrollment does not match "
                                      "specialization cohort.",
                           "details": {"specialization_id": spec.id,
                                       "subject_id": subj.id}}])
        a = TeachingAssignment(
            faculty_id=faculty_id, subject_id=subject_id,
            session_type=session_type, section_id=None, lab_group_id=None,
            specialization_id=spec.id,
            periods_per_week=periods_per_week, block_length=block_length)
        db.session.add(a)
        db.session.commit()
        new_total = prior_total + periods_per_week
        message = (f"Specialization assignment added for '{spec.name}'. "
                   f"{fac.name}'s weekly load is now {new_total} hrs "
                   f"(was {prior_total}).")
        category = "success"
        if fac.weekly_max_hours and new_total > fac.weekly_max_hours:
            message += (f" ⚠ This exceeds their configured max of "
                        f"{fac.weekly_max_hours} hrs/week.")
            category = "warning"
        return jsonify({"ok": True, "message": message, "category": category,
                        "assignment": {"id": a.id, "group": a.group_label(),
                                       "specialization_id": spec.id},
                        "faculty_load": {"before": prior_total,
                                         "after": new_total}}), 201

    subject = _subject_for_assignment(_required_int(data, "subject_id"))
    if session_type == "theory":
        section = _sections_for_subject(
            subject, [_required_int(data, "section_id")])[0]
        a = TeachingAssignment(
            faculty_id=faculty_id, subject_id=subject.id,
            session_type="theory", section_id=section.id,
            periods_per_week=periods_per_week, block_length=block_length)
    else:
        group = _lab_groups_for_subject(
            subject, [_required_int(data, "lab_group_id")])[0]
        a = TeachingAssignment(
            faculty_id=faculty_id, subject_id=subject.id,
            session_type="practical", lab_group_id=group.id,
            periods_per_week=periods_per_week, block_length=block_length)
    db.session.add(a)
    db.session.commit()

    new_total = prior_total + periods_per_week
    message = (f"Teaching assignment added. {fac.name}'s weekly load is now "
               f"{new_total} hrs (was {prior_total}).")
    category = "success"
    if fac.weekly_max_hours and new_total > fac.weekly_max_hours:
        message += (f" ⚠ This exceeds their configured max of "
                    f"{fac.weekly_max_hours} hrs/week.")
        category = "warning"
    return jsonify({"ok": True, "message": message, "category": category,
                    "assignment": {"id": a.id, "group": a.group_label()},
                    "faculty_load": {"before": prior_total, "after": new_total}}), 201


def _session_type_field(data):
    session_type = _require_str(data, "session_type").lower()
    if session_type not in ("theory", "practical"):
        raise ApiError("Invalid input.", 422,
                       {"session_type": "Choose Theory or Practical (Lab)."})
    return session_type


def _hours_fields(data):
    periods_per_week = _required_int(data, "periods_per_week")
    block_length = _required_int(data, "block_length")
    if periods_per_week < 1:
        message = "Hours/week must be at least 1."
        raise ApiError(message, 422, {"periods_per_week": message})
    if block_length < 1 or block_length > periods_per_week:
        message = (f"Block length ({block_length}) can't exceed periods/week "
                   f"({periods_per_week}).") if block_length >= 1 else (
                   "Block length must be at least 1.")
        raise ApiError(message, 422, {"block_length": message})
    cfg = _get_config()
    num_periods = len(cfg.period_list()) if cfg else 0
    if num_periods and block_length > num_periods:
        message = (f"A block of {block_length} hours can't fit in a "
                   f"{num_periods}-period day.")
        raise ApiError(message, 422, {"block_length": message})
    return periods_per_week, block_length


def _subject_for_assignment(subject_id):
    subject = Subject.query.get(subject_id)
    if not subject:
        raise ApiError("Subject not found.", 404,
                       {"subject_id": "This subject no longer exists."})
    return subject


def _enrollment_label(enrollment_id):
    e = Enrollment.query.get(enrollment_id)
    if not e:
        return "another class"
    return f"{e.program.name if e.program else '?'} {e.year_label}"


def _sections_for_subject(subject, section_ids):
    """Load sections, requiring each to belong to the subject's class/year."""
    rows = {s.id: s for s in Section.query.filter(
        Section.id.in_(section_ids)).all()} if section_ids else {}
    out = []
    for sid in section_ids:
        s = rows.get(sid)
        if s is None:
            raise ApiError("Section not found.", 404,
                           {"section_id": f"Section {sid} no longer exists."})
        if s.enrollment_id != subject.enrollment_id:
            message = (f"'{subject.name}' is a "
                       f"{_enrollment_label(subject.enrollment_id)} subject, "
                       f"but section {s.name} belongs to "
                       f"{_enrollment_label(s.enrollment_id)}.")
            raise ApiError(message, 422, {"section_id": message},
                           code="SUBJECT_SECTION_MISMATCH",
                           details={"subject_id": subject.id,
                                    "section_id": s.id})
        out.append(s)
    return out


def _lab_groups_for_subject(subject, lab_group_ids):
    rows = {g.id: g for g in LabGroup.query.filter(
        LabGroup.id.in_(lab_group_ids)).all()} if lab_group_ids else {}
    out = []
    for gid in lab_group_ids:
        g = rows.get(gid)
        if g is None or g.section is None:
            raise ApiError("Lab group not found.", 404,
                           {"lab_group_id": f"Lab group {gid} no longer exists."})
        if g.section.enrollment_id != subject.enrollment_id:
            message = (f"'{subject.name}' is a "
                       f"{_enrollment_label(subject.enrollment_id)} subject, "
                       f"but lab group {g.name} belongs to "
                       f"{_enrollment_label(g.section.enrollment_id)}.")
            raise ApiError(message, 422, {"lab_group_id": message},
                           code="SUBJECT_SECTION_MISMATCH",
                           details={"subject_id": subject.id,
                                    "lab_group_id": g.id})
        out.append(g)
    return out


def _id_list(data, field):
    raw = data.get(field)
    if raw in (None, ""):
        return []
    if not isinstance(raw, (list, tuple)):
        raw = [raw]
    out = []
    for item in raw:
        try:
            value = int(item)
        except (TypeError, ValueError):
            raise ApiError("Invalid input.", 422,
                           {field: "Must be a list of ids."})
        if value not in out:
            out.append(value)
    return out


@api_bp.route("/assignments/bulk", methods=["POST"])
@login_required
def api_assignment_bulk_create():
    """Assign one teacher + subject to many sections (or lab groups) at once.

    Payload: {faculty_id, subject_id, session_type, periods_per_week,
    block_length, section_ids: [...] (theory) | lab_group_ids: [...]
    (practical)}. All-or-nothing: every target is validated first (it
    must exist, belong to the subject's class/year, and not already have
    this subject of this type), then all assignments are created in one
    transaction.
    """
    data = _data()
    session_type = _session_type_field(data)
    faculty_id = _required_int(data, "faculty_id")
    periods_per_week, block_length = _hours_fields(data)
    fac = Faculty.query.get(faculty_id)
    if not fac:
        raise ApiError("Faculty not found.", 404,
                       {"faculty_id": "This teacher no longer exists."})
    subject = _subject_for_assignment(_required_int(data, "subject_id"))

    if session_type == "theory":
        ids = _id_list(data, "section_ids")
        if not ids:
            message = "Tick at least one section."
            raise ApiError(message, 422, {"section_ids": message})
        targets = _sections_for_subject(subject, ids)
        existing = TeachingAssignment.query.filter(
            TeachingAssignment.subject_id == subject.id,
            TeachingAssignment.session_type == "theory",
            TeachingAssignment.section_id.in_(ids)).all()
        taken = {a.section_id: a for a in existing}
        field_name = "section_ids"
    else:
        ids = _id_list(data, "lab_group_ids")
        if not ids:
            message = "Tick at least one lab group."
            raise ApiError(message, 422, {"lab_group_ids": message})
        targets = _lab_groups_for_subject(subject, ids)
        existing = TeachingAssignment.query.filter(
            TeachingAssignment.subject_id == subject.id,
            TeachingAssignment.session_type == "practical",
            TeachingAssignment.lab_group_id.in_(ids)).all()
        taken = {a.lab_group_id: a for a in existing}
        field_name = "lab_group_ids"

    clashes = [t for t in targets if t.id in taken]
    if clashes:
        parts = [f"{t.name} (already taught by "
                 f"{taken[t.id].faculty.name if taken[t.id].faculty else '?'})"
                 for t in clashes]
        message = (f"'{subject.name}' "
                   f"{'theory' if session_type == 'theory' else 'lab'} is "
                   f"already assigned for " + ", ".join(parts) +
                   ". Untick those, or use Reassign to change the teacher.")
        raise ApiError(message, 422, {field_name: message},
                       code="DUPLICATE_ASSIGNMENT",
                       details={"target_ids": [t.id for t in clashes]},
                       failures=[{"code": "DUPLICATE_ASSIGNMENT",
                                  "message": p, "details": {}}
                                 for p in parts])

    prior_total = db.session.query(
        func.coalesce(func.sum(TeachingAssignment.periods_per_week), 0)
    ).filter_by(faculty_id=faculty_id).scalar()
    created = []
    try:
        for t in targets:
            a = TeachingAssignment(
                faculty_id=faculty_id, subject_id=subject.id,
                session_type=session_type,
                section_id=t.id if session_type == "theory" else None,
                lab_group_id=t.id if session_type == "practical" else None,
                periods_per_week=periods_per_week, block_length=block_length)
            db.session.add(a)
            created.append(a)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise ApiError("Could not save the assignments. Nothing was changed.",
                       500, code=error_contract.INTERNAL_ERROR)

    added = periods_per_week * len(created)
    new_total = prior_total + added
    n = len(created)
    message = (f"{fac.name} now teaches {subject.name} "
               f"({'theory' if session_type == 'theory' else 'lab'}) to "
               f"{n} {'section' if session_type == 'theory' else 'lab group'}"
               f"{'s' if n != 1 else ''}: "
               + ", ".join(t.name for t in targets)
               + f". Weekly load {prior_total} → {new_total} hrs.")
    category = "success"
    if fac.weekly_max_hours and new_total > fac.weekly_max_hours:
        message += (f" ⚠ This exceeds their configured max of "
                    f"{fac.weekly_max_hours} hrs/week.")
        category = "warning"
    return jsonify({"ok": True, "message": message, "category": category,
                    "created": len(created),
                    "assignments": [{"id": a.id, "group": a.group_label()}
                                    for a in created],
                    "faculty_load": {"before": prior_total,
                                     "after": new_total}}), 201


@api_bp.route("/assignments/<int:aid>/delete", methods=["POST"])
@login_required
def api_assignment_delete(aid):
    a = TeachingAssignment.query.get(aid)
    if not a:
        raise ApiError("Assignment not found.", 404)
    report = _run_delete(deletion.delete_assignment, a)
    return jsonify({"ok": True,
                    "message": _deleted_message("Assignment", report),
                    "removed": report.counts})


# -------------------------------------- faculty reassignment/swap (6H)
# Thin ownership operations: every rule lives in
# backend/faculty_reassignment.py and backend/faculty_swaps.py. Routes
# only parse the request shape, call the domain service, and map the
# structured result/error onto the ApiError envelope (code/details/
# failures preserved verbatim for the future frontend).
def _assignment_json(a):
    """Serialize one TeachingAssignment (same fields as GET /assignments,
    plus specialization_id for spec assignments)."""
    return {"id": a.id, "faculty_id": a.faculty_id,
            "faculty_name": a.faculty.name if a.faculty else "?",
            "subject_id": a.subject_id,
            "subject_name": a.subject.name if a.subject else "?",
            "session_type": a.session_type,
            "section_id": a.section_id, "lab_group_id": a.lab_group_id,
            "specialization_id": getattr(a, "specialization_id", None),
            "group": a.group_label(),
            "periods_per_week": a.periods_per_week,
            "block_length": a.block_length}


def _reassign_api_error(exc):
    """Map FacultyReassignmentError onto the structured ApiError envelope."""
    payload = exc.to_payload()
    # 404 is reserved for missing assignment/faculty; every failed
    # placement validation (including unknown room) is a 422.
    status = 404 if payload["code"] in ("UNKNOWN_ASSIGNMENT",
                                        "UNKNOWN_FACULTY") else 422
    raise ApiError(payload["error"], status, None,
                   code=payload["code"], details=payload["details"],
                   failures=payload["failures"])


def _reassign_failures_api_error(failures):
    """Structured ApiError for a dry-run reassignment failure list."""
    primary = failures[0]
    raise ApiError(primary.message, 422, None,
                   code=primary.code, details=primary.details,
                   failures=[{"code": f.code, "message": f.message,
                              "details": f.details} for f in failures])


def _swap_api_error(exc):
    """Map FacultySwapError onto the structured ApiError envelope."""
    payload = exc.to_payload()
    # 404 is reserved for missing assignments; every failed placement
    # validation (including unknown room) is a 422.
    status = 404 if payload["code"] == "UNKNOWN_ASSIGNMENT" else 422
    raise ApiError(payload["error"], status, None,
                   code=payload["code"], details=payload["details"],
                   failures=payload["failures"])


def _swap_failures_api_error(failures):
    """Structured ApiError for a dry-run swap failure list."""
    primary = failures[0]
    raise ApiError(primary.message, 422, None,
                   code=primary.code, details=primary.details,
                   failures=[{"code": f.code, "message": f.message,
                              "details": f.details} for f in failures])


@api_bp.route("/assignments/<int:aid>/validate-reassign", methods=["POST"])
@login_required
def api_validate_reassign(aid):
    """DRY-RUN: check whether a faculty reassignment would be valid.

    Payload: {faculty_id} — only this field is read. No mutation.
    """
    from backend import faculty_reassignment as fr_svc
    data = _data()
    faculty_id = _required_int(data, "faculty_id")
    try:
        result = fr_svc.validate_reassignment(db, aid, faculty_id)
    except fr_svc.FacultyReassignmentError as exc:
        _reassign_api_error(exc)
    if not result.ok:
        _reassign_failures_api_error(result.failures)
    if result.noop:
        return jsonify({"ok": True, "noop": True, "dry_run": True,
                        "message": "Assignment already uses this faculty; "
                                   "nothing would change.",
                        "assignment_id": result.assignment_id,
                        "current_faculty_id": result.current_faculty_id,
                        "new_faculty_id": result.new_faculty_id,
                        "scheduled_class_ids": result.scheduled_class_ids,
                        "warning": result.warning})
    return jsonify({"ok": True, "noop": False, "dry_run": True,
                    "message": "Reassignment is valid.",
                    "assignment_id": result.assignment_id,
                    "current_faculty_id": result.current_faculty_id,
                    "new_faculty_id": result.new_faculty_id,
                    "scheduled_class_ids": result.scheduled_class_ids,
                    "warning": result.warning})


@api_bp.route("/assignments/<int:aid>/reassign", methods=["POST"])
@login_required
def api_reassign_assignment(aid):
    """REASSIGN: atomically change one assignment's faculty (no schedule
    regeneration; placements preserved). On failure nothing is modified.
    """
    from backend import faculty_reassignment as fr_svc
    data = _data()
    faculty_id = _required_int(data, "faculty_id")
    try:
        assignment, result = fr_svc.reassign_faculty(db, aid, faculty_id)
    except fr_svc.FacultyReassignmentError as exc:
        _reassign_api_error(exc)
    if result.noop:
        return jsonify({"ok": True, "noop": True,
                        "message": "Assignment already uses this faculty; "
                                   "nothing changed.",
                        "assignment": _assignment_json(assignment)})
    return jsonify({"ok": True, "noop": False,
                    "message": f"Assignment {assignment.id} reassigned to "
                               f"{assignment.faculty.name if assignment.faculty else '?'}.",
                    "assignment": _assignment_json(assignment),
                    "result": {"assignment_id": result.assignment_id,
                               "previous_faculty_id":
                                   result.current_faculty_id,
                               "faculty_id": result.new_faculty_id,
                               "scheduled_class_ids":
                                   result.scheduled_class_ids,
                               "noop": False,
                               "warning": result.warning}})


@api_bp.route("/assignments/validate-swap", methods=["POST"])
@login_required
def api_validate_swap():
    """DRY-RUN: check whether a faculty swap would be valid (no mutation).

    Payload: {assignment_a_id, assignment_b_id}.
    """
    from backend import faculty_swaps as fs_svc
    data = _data()
    a_id = _required_int(data, "assignment_a_id")
    b_id = _required_int(data, "assignment_b_id")
    try:
        result = fs_svc.validate_faculty_swap(db, a_id, b_id)
    except fs_svc.FacultySwapError as exc:
        _swap_api_error(exc)
    if not result.ok:
        _swap_failures_api_error(result.failures)
    if result.noop:
        return jsonify({"ok": True, "noop": True, "dry_run": True,
                        "message": "Both assignments already use the same "
                                   "faculty; nothing would change.",
                        "assignment_a_id": result.assignment_a_id,
                        "assignment_b_id": result.assignment_b_id,
                        "faculty_a_id": result.faculty_a_id,
                        "faculty_b_id": result.faculty_b_id,
                        "scheduled_class_ids_a":
                            result.scheduled_class_ids_a,
                        "scheduled_class_ids_b":
                            result.scheduled_class_ids_b,
                        "warnings": result.warnings})
    return jsonify({"ok": True, "noop": False, "dry_run": True,
                    "message": "Swap is valid.",
                    "assignment_a_id": result.assignment_a_id,
                    "assignment_b_id": result.assignment_b_id,
                    "faculty_a_id": result.faculty_a_id,
                    "faculty_b_id": result.faculty_b_id,
                    "scheduled_class_ids_a": result.scheduled_class_ids_a,
                    "scheduled_class_ids_b": result.scheduled_class_ids_b,
                    "warnings": result.warnings})


@api_bp.route("/assignments/swap", methods=["POST"])
@login_required
def api_swap_assignments():
    """SWAP: atomically exchange two assignments' faculties (placements
    preserved). On failure nothing is modified — never half-swapped.
    """
    from backend import faculty_swaps as fs_svc
    data = _data()
    a_id = _required_int(data, "assignment_a_id")
    b_id = _required_int(data, "assignment_b_id")
    try:
        assignment_a, assignment_b, result = fs_svc.swap_faculty(
            db, a_id, b_id)
    except fs_svc.FacultySwapError as exc:
        _swap_api_error(exc)
    if result.noop:
        return jsonify({"ok": True, "noop": True,
                        "message": "Both assignments already use the same "
                                   "faculty; nothing changed.",
                        "assignments": [_assignment_json(assignment_a),
                                        _assignment_json(assignment_b)]})
    return jsonify({"ok": True, "noop": False,
                    "message": f"Assignments {assignment_a.id} and "
                               f"{assignment_b.id} swapped faculties.",
                    "assignments": [_assignment_json(assignment_a),
                                    _assignment_json(assignment_b)],
                    "result": {"assignment_a_id": result.assignment_a_id,
                               "assignment_b_id": result.assignment_b_id,
                               "faculty_a_id": result.faculty_a_id,
                               "faculty_b_id": result.faculty_b_id,
                               "scheduled_class_ids_a":
                                   result.scheduled_class_ids_a,
                               "scheduled_class_ids_b":
                                   result.scheduled_class_ids_b,
                               "noop": False,
                               "warnings": result.warnings}})


# ------------------------------------------------------------------- import
@api_bp.route("/import/rooms", methods=["POST"])
@login_required
def api_import_rooms():
    # Same pipeline and messages as the Jinja rooms import.
    file = request.files.get("file")
    if not file or file.filename == "":
        raise ApiError("Choose a rooms CSV file first.", 422, {"file": "Choose a rooms CSV file first."})
    counts, errors = csv_import.import_rooms_csv(file)
    return jsonify({"ok": True,
                    "message": f"Rooms import: {counts['created']} created, {counts['updated']} updated.",
                    "counts": counts, "errors": errors})


@api_bp.route("/import/workload", methods=["POST"])
@login_required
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


# --------------------------------------------------------------- generation
@api_bp.route("/schedule/run", methods=["POST"])
@login_required
def api_schedule_run():
    # One generation at a time: a second click (or a second admin) while a
    # solve is running gets a clear 409 instead of racing the first run.
    from backend import solver_runner
    try:
        solver_runner.acquire_generation_slot()
    except solver_runner.GenerationBusy:
        raise ApiError("A timetable is already being generated. Wait for it "
                       "to finish, then try again.", 409,
                       code="GENERATION_IN_PROGRESS")
    try:
        return _schedule_run_locked()
    finally:
        solver_runner.release_generation_slot()


def _solver_inputs_ok(assignments):
    """Split assignments into schedulable ones and problems.

    Returns (usable_assignments, problems). Rows whose teacher, subject or
    group no longer exists (left by old bare deletes; the startup cleanup
    removes them) are skipped, since they are invisible in the UI and must
    not be scheduled. Rows with impossible hours are returned as problems,
    which block the run with a precise message instead of crashing the
    solver.
    """
    usable, problems = [], []
    for a in assignments:
        label = (f"{a.faculty.name if a.faculty else '?'} — "
                 f"{a.subject.name if a.subject else '?'} ({a.group_label()})")
        if a.faculty is None or a.subject is None:
            continue
        if a.specialization_id is None:
            if a.session_type == "practical" and a.lab_group is None:
                continue
            if a.session_type != "practical" and a.section is None:
                continue
        ppw, blk = a.periods_per_week or 0, a.block_length or 0
        if ppw < 1 or blk < 1 or blk > ppw:
            problems.append(f"{label}: {ppw} hrs/week with blocks of {blk} "
                            f"is not valid.")
            continue
        usable.append(a)
    return usable, problems


def _schedule_run_locked():
    # Invokes the EXISTING scheduler with the EXACT same inputs the Jinja
    # route uses (same time limit, same persistence semantics).
    # Phase 6E: locked interdepartment blocks enter the solver as fixed
    # pre-solve occupancy (never moved); on SUCCESS only non-locked rows
    # are replaced, on FAILURE the previous schedule is preserved untouched.
    cfg = _get_config()
    assignments, input_problems = _solver_inputs_ok(
        TeachingAssignment.query.order_by(TeachingAssignment.id).all())
    if input_problems:
        message = ("Some teaching assignments have invalid hours. Fix them "
                   "on the Assignments page, then generate again: "
                   + " ".join(input_problems[:5]))
        raise ApiError(message, 422, code=error_contract.SCHEDULING_FAILED,
                       details={"reason": message},
                       failures=[{"code": "INVALID_ASSIGNMENT",
                                  "message": p, "details": {}}
                                 for p in input_problems[:50]])
    rooms = Room.query.order_by(Room.id).all()
    faculty_unavail = {f.id: f.unavailable_set() for f in Faculty.query.all()}
    days = cfg.day_list()
    periods = cfg.period_list()
    try:
        from backend import locked_blocks as lb_svc
        locked_placements = lb_svc.query_locked_placements()
    except Exception:
        locked_placements = []
    locked_ids = sorted({p.get("locked_block_id") for p in locked_placements
                         if p.get("locked_block_id") is not None})

    # Phase 6F: specialization cohorts enter the solver as synchronized
    # sessions (same day/start per session index; rooms/faculty may differ).
    try:
        from backend import specializations as spec_svc
        specialization_data = spec_svc.query_spec_info(db)
    except Exception:
        specialization_data = {}
    # Drop empty specs (no memberships): configured but not schedulable.
    specialization_data = {sid: info for sid, info in
                           (specialization_data or {}).items()
                           if (info.get("section_ids") and
                               (info.get("total_students", 0) or 0) > 0)}

    # Phase 6I: section home-room preferences enter the solver as a
    # strictly subordinate soft objective (never a constraint). Dangling
    # ids (room deleted after configuration) are dropped by the
    # scheduler normalizer; a missing column on legacy databases means
    # no preferences at all.
    try:
        preferred_theory_rooms = {
            s.id: s.preferred_theory_room_id
            for s in Section.query.all()
            if getattr(s, "preferred_theory_room_id", None) is not None
        }
    except Exception:
        preferred_theory_rooms = {}

    # Phase 6J: faculty custom preferences enter the solver the same way
    # (soft objective only, never a constraint). Malformed/legacy rows
    # are dropped by the scheduler normalizer; a missing table on legacy
    # databases means no preferences at all.
    try:
        from backend import faculty_preferences as fp_svc
        faculty_pref_rows = fp_svc.query_scheduler_rows(db)
    except Exception:
        faculty_pref_rows = []

    from flask import current_app
    solver_kwargs = dict(
        locked_placements=locked_placements,
        specialization_data=specialization_data,
        preferred_theory_rooms=preferred_theory_rooms,
        faculty_preferences=faculty_pref_rows,
    )
    break_after = cfg.break_after_periods if cfg.break_after_periods else None
    time_limit = int(current_app.config.get("SOLVER_TIME_LIMIT", 30) or 30)
    if current_app.config.get("SOLVER_ISOLATION"):
        # Production path: solve in a child process so a native OR-Tools
        # crash can never take the web server down (see solver_runner.py).
        from backend import solver_runner
        payload = solver_runner.build_payload(
            assignments=assignments, rooms=rooms,
            faculty_unavailable=faculty_unavail, days=days,
            num_periods=len(periods), break_after=break_after,
            max_consecutive=cfg.max_consecutive_teaching,
            time_limit_seconds=time_limit, **solver_kwargs)
        # The solve can take a while: don't hold the SQLite read
        # transaction open meanwhile.
        db.session.rollback()
        try:
            status, placements, message = solver_runner.run_isolated(payload)
        except solver_runner.SolverCrashed as exc:
            raise ApiError(exc.message, 500, code="SOLVER_CRASHED",
                           details={"reason": "solver process failed",
                                    "exit_code": exc.exit_code})
        # Re-read the assignments in this session for the persistence step.
        assignments = TeachingAssignment.query.order_by(
            TeachingAssignment.id).all()
        live_ids = {a.id for a in assignments}
        if any(p["assignment_id"] not in live_ids for p in placements):
            raise ApiError("Teaching assignments changed while the timetable "
                           "was being generated. Generate again.", 409,
                           code="GENERATION_STALE")
    else:
        status, placements, message = run_scheduler(
            assignments, rooms, faculty_unavail, days, len(periods),
            break_after, cfg.max_consecutive_teaching,
            time_limit_seconds=time_limit, **solver_kwargs)

    if status in ("INFEASIBLE", "NO_SESSIONS", "UNKNOWN", "MODEL_INVALID"):
        # FAILURE: preserve the previous schedule — nothing is deleted or
        # written here. Locked-caused infeasibility carries a structured
        # SCHEDULING_INFEASIBLE payload identifying the blocking locks.
        # Phase 6F: specialization infeasibility carries its stable code
        # (SPECIALIZATION_SYNC/CAPACITY/OVERLAP/...) for administrators.
        # Phase 6T: UNKNOWN (solver timeout/inconclusive) is never reported
        # as infeasible — it returns SCHEDULING_FAILED with timeout details.
        # MODEL_INVALID (solver rejected the model) is a sanitized 500.
        if status == "MODEL_INVALID":
            raise ApiError(error_contract.INTERNAL_ERROR_MESSAGE, 500,
                           code=error_contract.INTERNAL_ERROR,
                           details={"reason": "scheduling model rejected"})
        if status == "UNKNOWN":
            reason = message or "time limit reached"
            raise ApiError(f"Scheduling did not complete: {message}", 422,
                           code=error_contract.SCHEDULING_FAILED,
                           details={"reason": reason,
                                    "status": "UNKNOWN",
                                    "timeout": True},
                           failures=[{"code": error_contract.SCHEDULING_FAILED,
                                      "message": reason,
                                      "details": {"status": "UNKNOWN"}}])
        msg = message or ""
        for _code in ("SPECIALIZATION_SYNC", "SPECIALIZATION_CAPACITY",
                      "SPECIALIZATION_OVERLAP", "SPECIALIZATION_ENROLLMENT",
                      "SPECIALIZATION_MEMBERSHIP"):
            if _code in msg:
                raise ApiError(
                    f"Scheduling failed: {msg}", 422, code=_code,
                    details={"reason": msg},
                    failures=[{"code": _code, "message": msg,
                               "details": {}}])
        if locked_ids and status == "INFEASIBLE":
            raise ApiError(
                f"Scheduling failed: {message}", 422,
                code="SCHEDULING_INFEASIBLE",
                details={"locked_block_ids": locked_ids,
                         "reason": message or "locked placements leave no feasible schedule"},
                failures=[{"code": "SCHEDULING_INFEASIBLE",
                           "message": message or "",
                           "details": {"locked_block_ids": locked_ids}}])
        raise ApiError(f"Scheduling failed: {message}", 422,
                         code=error_contract.SCHEDULING_FAILED,
                         details={"reason": message or "no sessions"})

    # SUCCESS: atomically replace non-locked rows; locked rows stay exactly
    # where they are (same day/start/length/room/faculty).
    # Phase 6F: specialization slots are scheduler output (synchronized
    # pattern persisted per spec); spec classes link via slot_id.
    run_id = uuid.uuid4().hex[:10]
    try:
        db.session.query(ScheduledClass).filter(
            ScheduledClass.is_locked.is_(False)).delete(synchronize_session=False)
    except Exception:
        # Pre-6C database without lock columns: legacy wipe-and-replace.
        db.session.rollback()
        ScheduledClass.query.delete()
    # Separate normal vs specialization placements (spec assignments carry
    # specialization_id; ScheduledClass stays the source of truth).
    try:
        from backend.models import SpecializationSlot
        _assign_spec = {a.id: getattr(a, "specialization_id", None)
                        for a in assignments}
    except Exception:
        SpecializationSlot = None
        _assign_spec = {}
    _spec_slots_cache = {}  # (spec_id, day, start, length) -> slot_id
    for p in placements:
        spec_id = _assign_spec.get(p["assignment_id"])
        slot_id = None
        if spec_id is not None and SpecializationSlot is not None:
            key = (spec_id, p["day"], p["start_period"], p["length"])
            slot_id = _spec_slots_cache.get(key)
            if slot_id is None:
                existing = SpecializationSlot.query.filter_by(
                    specialization_id=spec_id, day=p["day"],
                    start_period=p["start_period"],
                    length=p["length"]).first()
                if existing is None:
                    row = SpecializationSlot(
                        specialization_id=spec_id, day=p["day"],
                        start_period=p["start_period"], length=p["length"])
                    db.session.add(row)
                    db.session.flush()
                    slot_id = row.id
                else:
                    slot_id = existing.id
                _spec_slots_cache[key] = slot_id
        db.session.add(ScheduledClass(
            assignment_id=p["assignment_id"], day=p["day"], start_period=p["start_period"],
            length=p["length"], room_id=p["room_id"], run_id=run_id,
            slot_id=slot_id))
    # Prune stale specialization slots no longer referenced by any class
    # (keeps the synchronized pattern exactly equal to the schedule).
    try:
        if SpecializationSlot is not None:
            live_slot_ids = set(_spec_slots_cache.values())
            # Keep slots that still back a locked class (locked rows were
            # preserved above and were not re-emitted in placements).
            for sc in ScheduledClass.query.filter(
                    ScheduledClass.slot_id.isnot(None)).all():
                if sc.slot_id is not None:
                    live_slot_ids.add(sc.slot_id)
            if live_slot_ids:
                SpecializationSlot.query.filter(
                    ~SpecializationSlot.id.in_(live_slot_ids)).delete(
                        synchronize_session=False)
            else:
                # No spec schedule at all: clear orphan slots only when no
                # spec classes remain (never touch unscheduled config? slots
                # ARE schedule output in 6F, so empty schedule clears them).
                if ScheduledClass.query.filter(
                        ScheduledClass.slot_id.isnot(None)).count() == 0:
                    SpecializationSlot.query.delete()
    except Exception:
        pass
    db.session.commit()
    return jsonify({"ok": True,
                    "message": f"Timetable generated ({status}). {len(placements)} class blocks placed.",
                    "status": status, "placements": len(placements), "run_id": run_id,
                    "locked_preserved": len(locked_ids),
                    "specializations_scheduled": len(_spec_slots_cache)})


# ------------------------------------------------------- locked blocks (6E)
@api_bp.route("/locked-blocks", methods=["GET"])
@login_required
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


@api_bp.route("/locked-blocks", methods=["POST"])
@login_required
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


@api_bp.route("/locked-blocks/<int:bid>/delete", methods=["POST"])
@login_required
def api_locked_block_delete(bid):
    """DELETE/CANCEL: atomically remove a LockedBlock + its ScheduledClass.

    Removal only frees resources, so it is always permitted once the block
    exists; both rows are removed together (never a dangling class).
    """
    from backend import locked_blocks as lb_svc
    try:
        lb_svc.delete_locked_block(db, bid)
    except lb_svc.LockedBlockError as exc:
        payload = exc.to_payload()
        raise ApiError(payload["error"], 404 if "does not exist" in payload["error"] else 422,
                       code=payload["code"], details=payload["details"],
                       failures=payload["failures"])
    return jsonify({"ok": True, "message": "Locked block deleted."})


# ------------------------------------------------ manual editing (6G)
@api_bp.route("/schedule/classes", methods=["GET"])
@login_required
def api_schedule_classes():
    """READ: full scheduled-class list for the interactive editor (6O).

    Returns every ScheduledClass display-ready via _scheduled_class_json
    (id, assignment, day/start/length, room + names, lock + specialization
    linkage) plus the config-derived day/period structure. Read-only:
    SELECTs only, no scheduler invocation, no mutation. Existing
    timetable-view responses are unchanged; this endpoint only adds the
    per-class identity the lane-cell payload deliberately omits.
    """
    cfg = _get_config()
    classes = ScheduledClass.query.order_by(ScheduledClass.id).all()
    return jsonify({"classes": [_scheduled_class_json(sc) for sc in classes],
                    "days": cfg.day_list() if cfg else [],
                    "periods": cfg.period_list() if cfg else [],
                    "break_after": cfg.break_after_periods if cfg else None,
                    "has_schedule": len(classes) > 0})


def _scheduled_class_json(sc):
    """Serialize one ScheduledClass with assignment context for the move API.

    ScheduledClass stays the source of truth; section/faculty/room views
    derive from it, so a successful move propagates immediately.
    """
    a = sc.assignment
    subj = a.subject.name if a and a.subject else "?"
    fac = a.faculty.name if a and a.faculty else "?"
    room = sc.room.name if sc.room else "?"
    section = lab_group = specialization = None
    section_id = lab_group_id = specialization_id = None
    if a is not None:
        if getattr(a, "specialization_id", None) is not None:
            specialization_id = a.specialization_id
            specialization = a.specialization.name \
                if getattr(a, "specialization", None) else \
                f"specialization:{specialization_id}"
        elif a.session_type == "practical" and a.lab_group is not None:
            lab_group_id = a.lab_group_id
            lab_group = a.lab_group.name
        elif a.section is not None:
            section_id = a.section_id
            section = a.section.name
    return {"id": sc.id, "assignment_id": sc.assignment_id,
            "day": sc.day, "start_period": sc.start_period,
            "length": sc.length, "room_id": sc.room_id, "room": room,
            "subject": subj, "subject_id": a.subject_id if a else None,
            "faculty": fac, "faculty_id": a.faculty_id if a else None,
            "session_type": a.session_type if a else None,
            "section_id": section_id, "section": section,
            "lab_group_id": lab_group_id, "lab_group": lab_group,
            "specialization_id": specialization_id,
            "specialization": specialization,
            "run_id": sc.run_id, "is_locked": bool(sc.is_locked),
            "slot_id": sc.slot_id, "locked_block_id": sc.locked_block_id}


def _manual_edit_api_error(exc):
    """Map ManualEditError onto the structured ApiError envelope."""
    payload = exc.to_payload()
    # 404 is reserved for a missing scheduled class; every failed
    # placement validation (unknown room included) is a 422.
    status = 404 if (payload["code"] == "MANUAL_EDIT_INVALID"
                     and "Scheduled class" in payload["error"]
                     and "does not exist" in payload["error"]) else 422
    primary = exc.failures[0] if exc.failures else None
    field_errors = None
    if primary and primary.code in ("UNKNOWN_DAY", "PERIOD_OUT_OF_RANGE",
                                    "BLOCK_GEOMETRY", "BREAK_SPAN",
                                    "UNKNOWN_ROOM"):
        field_errors = {"placement": primary.message}
    raise ApiError(payload["error"], status, field_errors,
                   code=payload["code"], details=payload["details"],
                   failures=payload["failures"])


def _move_failures_api_error(failures):
    """Structured ApiError for a dry-run validation failure list."""
    primary = failures[0]
    field_errors = None
    if primary.code in ("UNKNOWN_DAY", "PERIOD_OUT_OF_RANGE",
                        "BLOCK_GEOMETRY", "BREAK_SPAN", "UNKNOWN_ROOM"):
        field_errors = {"placement": primary.message}
    raise ApiError(primary.message, 422, field_errors,
                   code=primary.code, details=primary.details,
                   failures=[{"code": f.code, "message": f.message,
                              "details": f.details} for f in failures])


@api_bp.route("/schedule/classes/<int:cid>/validate-move", methods=["POST"])
@login_required
def api_validate_move(cid):
    """DRY-RUN: check whether a manual move would be valid (no mutation).

    Payload: {day, start_period, room_id} — only these three fields are
    read; anything else in the body is ignored. Lets the future drag/drop
    editor ask "can this class be moved here?" using exactly the same
    validation as the move itself.
    """
    from backend import manual_edits as me_svc
    data = _data()
    day = _require_str(data, "day")
    start_period = _required_int(data, "start_period")
    room_id = _required_int(data, "room_id")
    try:
        result = me_svc.validate_move_candidate(
            db, cid, day=day, start_period=start_period, room_id=room_id)
    except me_svc.ManualEditError as exc:
        _manual_edit_api_error(exc)
    if not result.ok:
        _move_failures_api_error(result.failures)
    if result.noop:
        return jsonify({"ok": True, "noop": True,
                        "message": "Class is already at the requested "
                                   "placement; nothing to change.",
                        "candidate": result.candidate,
                        "current": result.current})
    return jsonify({"ok": True, "noop": False,
                    "message": "Move is valid.",
                    "candidate": result.candidate,
                    "current": result.current})


@api_bp.route("/schedule/classes/<int:cid>/move", methods=["POST"])
@login_required
def api_move_class(cid):
    """MOVE: atomically relocate one scheduled class (day/start/room).

    Only day, start_period, and room_id are accepted; assignment, length,
    run_id, lock, and slot linkage are preserved and cannot be changed
    through this endpoint. On failure nothing is modified (atomic).
    """
    from backend import manual_edits as me_svc
    data = _data()
    day = _require_str(data, "day")
    start_period = _required_int(data, "start_period")
    room_id = _required_int(data, "room_id")
    try:
        sc, result = me_svc.move_scheduled_class(
            db, cid, day=day, start_period=start_period, room_id=room_id)
    except me_svc.ManualEditError as exc:
        _manual_edit_api_error(exc)
    if result.noop:
        return jsonify({"ok": True, "noop": True,
                        "message": "Class is already at the requested "
                                   "placement; nothing changed.",
                        "scheduled_class": _scheduled_class_json(sc)})
    return jsonify({"ok": True, "noop": False,
                    "message": f"Scheduled class {sc.id} moved to {sc.day} "
                               f"period {sc.start_period} (room {sc.room_id}).",
                    "scheduled_class": _scheduled_class_json(sc)})


# ------------------------------------------------- specializations (6F)
def _spec_payload(spec_id):
    """Full schedule payload for one specialization (future frontend)."""
    from backend.models import (ScheduledClass, Specialization,
                                SpecializationMembership, SpecializationSlot,
                                TeachingAssignment)
    from backend import specializations as spec_svc
    spec = Specialization.query.get(spec_id)
    if not spec:
        return None
    mems = SpecializationMembership.query.filter_by(
        specialization_id=spec.id).all()
    slots = SpecializationSlot.query.filter_by(
        specialization_id=spec.id).order_by(
            SpecializationSlot.day, SpecializationSlot.start_period).all()
    assign_ids = [a.id for a in TeachingAssignment.query.filter_by(
        specialization_id=spec.id).all()]
    if assign_ids:
        classes = ScheduledClass.query.filter(
            ScheduledClass.assignment_id.in_(assign_ids)).order_by(
                ScheduledClass.day, ScheduledClass.start_period).all()
    else:
        classes = []
    out_classes = []
    for sc in classes:
        a = TeachingAssignment.query.get(sc.assignment_id)
        fac = a.faculty.name if a and a.faculty else "?"
        room = sc.room.name if sc.room else "?"
        subj = a.subject.name if a and a.subject else "?"
        out_classes.append({"id": sc.id, "assignment_id": sc.assignment_id,
                            "subject": subj, "faculty": fac, "room": room,
                            "faculty_id": a.faculty_id if a else None,
                            "room_id": sc.room_id, "day": sc.day,
                            "start_period": sc.start_period,
                            "length": sc.length, "slot_id": sc.slot_id,
                            "session_type": a.session_type if a else spec.session_type})
    return spec_svc.specialization_json(
        spec, memberships=mems, slots=slots, scheduled=out_classes,
        total=sum(m.student_count for m in mems))


@api_bp.route("/specializations", methods=["GET"])
@login_required
def api_specializations_list():
    """READ: list specializations with memberships, slots, and schedule."""
    from backend.models import Specialization
    try:
        specs = Specialization.query.order_by(Specialization.id).all()
    except Exception:
        return jsonify({"specializations": []})
    return jsonify({"specializations": [_spec_payload(s.id) for s in specs]})


@api_bp.route("/specializations/<int:sid>", methods=["GET"])
@login_required
def api_specialization_get(sid):
    payload = _spec_payload(sid)
    if payload is None:
        raise ApiError("Specialization not found.", 404)
    return jsonify({"specialization": payload})


@api_bp.route("/specializations", methods=["POST"])
@login_required
def api_specialization_create():
    """CREATE: {name, enrollment_id, session_type?, block_length?,
    periods_per_week?}. Defaults keep the documented minimal payload
    {name, enrollment_id} working: theory / 1 / 2."""
    from backend import specializations as spec_svc
    data = _data()
    name = (data.get("name") or "").strip() \
        if isinstance(data.get("name"), str) else ""
    if not name:
        raise ApiError("Missing required fields.", 422,
                       {"name": "This field is required."})
    enrollment_id = _required_int(data, "enrollment_id")
    session_type = (data.get("session_type") or "theory").strip() \
        if isinstance(data.get("session_type"), str) \
        else (data.get("session_type") or "theory")
    block_length = _optional_int(data, "block_length", default=1)
    periods_per_week = _optional_int(data, "periods_per_week", default=2)
    try:
        spec = spec_svc.create_specialization(
            db, name=name, enrollment_id=enrollment_id,
            session_type=session_type, block_length=block_length,
            periods_per_week=periods_per_week)
    except spec_svc.SpecializationError as exc:
        payload = exc.to_payload()
        raise ApiError(payload["error"], 422, None, code=payload["code"],
                       details=payload["details"],
                       failures=payload["failures"])
    return jsonify({"ok": True,
                    "message": f"Specialization '{spec.name}' added.",
                    "specialization": _spec_payload(spec.id)}), 201


@api_bp.route("/specializations/<int:sid>/delete", methods=["POST"])
@login_required
def api_specialization_delete(sid):
    from backend import specializations as spec_svc
    try:
        spec_svc.delete_specialization(db, sid)
    except spec_svc.SpecializationError as exc:
        payload = exc.to_payload()
        raise ApiError(payload["error"], 404
                       if "does not exist" in payload["error"] else 422,
                       code=payload["code"], details=payload["details"],
                       failures=payload["failures"])
    return jsonify({"ok": True, "message": "Specialization deleted."})


@api_bp.route("/specializations/<int:sid>/memberships", methods=["POST"])
@login_required
def api_specialization_membership_upsert(sid):
    """Add/update membership (upsert): {section_id, student_count}."""
    from backend import specializations as spec_svc
    data = _data()
    section_id = _required_int(data, "section_id")
    student_count = _required_int(data, "student_count")
    try:
        row = spec_svc.add_or_update_membership(
            db, sid, section_id, student_count)
    except spec_svc.SpecializationError as exc:
        payload = exc.to_payload()
        raise ApiError(payload["error"], 422, None, code=payload["code"],
                       details=payload["details"],
                       failures=payload["failures"])
    return jsonify({"ok": True,
                    "message": "Membership saved.",
                    "membership": {"id": row.id,
                                   "specialization_id": row.specialization_id,
                                   "section_id": row.section_id,
                                   "student_count": row.student_count},
                    "specialization": _spec_payload(sid)}), 201


@api_bp.route("/specializations/<int:sid>/memberships/delete",
              methods=["POST"])
@login_required
def api_specialization_membership_delete(sid):
    """POST-style delete: {section_id}."""
    from backend import specializations as spec_svc
    data = _data()
    section_id = _required_int(data, "section_id")
    try:
        spec_svc.delete_membership(db, sid, section_id)
    except spec_svc.SpecializationError as exc:
        payload = exc.to_payload()
        raise ApiError(payload["error"], 404
                       if "No membership" in payload["error"] else 422,
                       code=payload["code"], details=payload["details"],
                       failures=payload["failures"])
    return jsonify({"ok": True, "message": "Membership deleted.",
                    "specialization": _spec_payload(sid)})


# ------------------------------------------------------------------ wiring
def init_api(app, login_manager):
    """Register the /api/* blueprint. The only app.py integration point."""
    from werkzeug.exceptions import MethodNotAllowed, NotFound

    app.register_blueprint(api_bp)

    @app.errorhandler(404)
    def _api_aware_not_found(err):
        # Unmatched /api/* URLs get JSON (blueprint handlers cannot catch
        # these: no route matched, so no blueprint is active). Every other
        # 404 keeps Werkzeug's default HTML page, exactly as today.
        if (request.path or "").startswith("/api/"):
            return error_contract.error_response(
                code=error_contract.NOT_FOUND,
                message="Not found.", status=404)
        return NotFound()

    @app.errorhandler(405)
    def _api_aware_method_not_allowed(err):
        # Phase 6U: wrong-method requests against existing /api/* routes
        # are raised at routing time, so the blueprint 405 handler never
        # sees them (Flask fell back to its default HTML page). API
        # callers get the unified JSON contract instead; every other 405
        # keeps Werkzeug's default HTML page, exactly as today.
        if (request.path or "").startswith("/api/"):
            return error_contract.error_response(
                code=error_contract.METHOD_NOT_ALLOWED,
                message="Method not allowed.", status=405)
        return MethodNotAllowed()

    @login_manager.unauthorized_handler
    def _api_aware_unauthorized():
        # Machine-readable 401 for API callers; every other request falls
        # through to Flask-Login's default (a plain 401 abort — no
        # login_view is configured since React owns the /login page)
        # by temporarily restoring the default handler for one call.
        if (request.blueprint == api_bp.name) or (request.path or "").startswith("/api/"):
            return error_contract.error_response(
                code=error_contract.AUTH_REQUIRED,
                message="Authentication required.", status=401)
        previous = login_manager.unauthorized_callback
        login_manager.unauthorized_callback = None
        try:
            return login_manager.unauthorized()
        finally:
            login_manager.unauthorized_callback = previous
