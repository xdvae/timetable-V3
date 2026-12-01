"""Shared JSON API helpers, serializers, and error handlers for domain blueprints."""
from flask import request
from sqlalchemy import func

from backend import errors as error_contract
from backend import export as exp
from backend.helpers import StaleVersionError
from backend.models import (
    Config,
    Faculty,
    LabGroup,
    Room,
    Section,
    TeachingAssignment,
    db,
)

TIMETABLE_VIEWS = ("section", "faculty", "room")


class ApiError(Exception):
    """Raise inside an API view to return a structured JSON error."""

    def __init__(self, message, status=422, field_errors=None, code=None,
                 details=None, failures=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.field_errors = field_errors
        self.code = code
        self.details = details
        self.failures = failures


def register_blueprint_error_handlers(bp):
    """Attach the Phase 6Q unified JSON error handlers to a blueprint."""

    @bp.errorhandler(ApiError)
    def _handle_api_error(err):
        return error_contract.error_response(
            code=err.code, message=err.message, status=err.status,
            details=err.details, field_errors=err.field_errors,
            failures=err.failures)

    @bp.errorhandler(StaleVersionError)
    def _handle_stale_version(err):
        return error_contract.error_response(
            code=error_contract.STALE_VERSION,
            message=err.message,
            status=409,
            details={
                "expected_version": err.expected_version,
                "current_version": err.current_version,
            },
        )

    @bp.errorhandler(404)
    def _handle_404(err):
        return error_contract.error_response(
            code=error_contract.NOT_FOUND, message="Not found.", status=404)

    @bp.errorhandler(405)
    def _handle_405(err):
        return error_contract.error_response(
            code=error_contract.METHOD_NOT_ALLOWED,
            message="Method not allowed.", status=405)

    @bp.errorhandler(400)
    def _handle_400(err):
        return error_contract.error_response(
            code=error_contract.BAD_REQUEST, message="Bad request.", status=400)

    @bp.errorhandler(Exception)
    def _handle_unexpected(err):
        from werkzeug.exceptions import HTTPException
        if not isinstance(err, HTTPException):
            # Log the real traceback server-side (the client still gets the
            # sanitized message) and drop the broken transaction so the
            # pooled connection is reusable by the next request.
            from flask import current_app
            current_app.logger.exception("Unhandled error on %s %s",
                                         request.method, request.path)
            try:
                db.session.rollback()
            except Exception:
                pass
        if isinstance(err, HTTPException):
            status = err.code or 500
            if status == 404:
                return error_contract.error_response(
                    code=error_contract.NOT_FOUND, message="Not found.", status=404)
            if status == 405:
                return error_contract.error_response(
                    code=error_contract.METHOD_NOT_ALLOWED,
                    message="Method not allowed.", status=405)
            if status == 400:
                return error_contract.error_response(
                    code=error_contract.BAD_REQUEST, message="Bad request.", status=400)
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


def _faculty_load_map():
    rows = db.session.query(
        TeachingAssignment.faculty_id,
        func.coalesce(func.sum(TeachingAssignment.periods_per_week), 0),
    ).group_by(TeachingAssignment.faculty_id).all()
    return {fid: total for fid, total in rows}


def _room_json(r):
    return {"id": r.id, "name": r.name, "room_type": r.room_type,
            "capacity": r.capacity, "equipment_count": r.equipment_count}


def _section_json(s):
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
            "lunch_mode": cfg.resolved_lunch_mode(),
            "lunch_window": [int(t) for t in (cfg.lunch_window or "").split(",")
                             if t.strip().isdigit()],
            "days": cfg.day_list(), "periods_list": cfg.period_list()}


def _cell_json(sc):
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


def _assignment_json(a):
    return {"id": a.id, "faculty_id": a.faculty_id,
            "faculty_name": a.faculty.name if a.faculty else "?",
            "subject_id": a.subject_id,
            "subject_name": a.subject.name if a.subject else "?",
            "session_type": a.session_type,
            "section_id": a.section_id, "lab_group_id": a.lab_group_id,
            "specialization_id": getattr(a, "specialization_id", None),
            "group": a.group_label(),
            "periods_per_week": a.periods_per_week,
            "block_length": a.block_length,
            "version": getattr(a, "version", 1),
            "updated_by": str(a.updated_by) if getattr(a, "updated_by", None) else None}


def _scheduled_class_json(sc):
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
            "slot_id": sc.slot_id, "locked_block_id": sc.locked_block_id,
            "version": getattr(sc, "version", 1),
            "updated_by": str(sc.updated_by) if getattr(sc, "updated_by", None) else None}
