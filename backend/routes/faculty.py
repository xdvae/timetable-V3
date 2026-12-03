"""Domain routes: faculty."""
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

faculty_bp = Blueprint("faculty", __name__, url_prefix="/api")
register_blueprint_error_handlers(faculty_bp)


@faculty_bp.route("/faculty", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
def api_faculty():
    faculty = Faculty.query.order_by(Faculty.name).all()
    loads = _faculty_load_map()
    return jsonify({"faculty": [_faculty_json(f, loads.get(f.id, 0)) for f in faculty]})


@faculty_bp.route("/faculty/<int:fid>/availability", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
def api_faculty_availability(fid):
    f = Faculty.query.get(fid)
    if not f:
        raise ApiError("Faculty not found.", 404)
    cfg = _get_config()
    return jsonify({"faculty": {"id": f.id, "name": f.name},
                    "days": cfg.day_list(), "periods": cfg.period_list(),
                    "unavailable": sorted(f.unavailable_set())})


@faculty_bp.route("/faculty", methods=["POST"])
@require_role("admin", "coordinator")
def api_faculty_create():
    data = _data()
    f = Faculty(name=_require_str(data, "name"),
                department=data.get("department", ""),
                faculty_type=data.get("faculty_type", "") or "regular",
                weekly_max_hours=_optional_int(data, "weekly_max_hours", default=None))
    db.session.add(f)
    db.session.commit()
    return jsonify({"ok": True, "message": f"Faculty '{f.name}' added.",
                    "faculty": _faculty_json(f, 0)}), 201


def _new_placeholder_teacher():
    """Next free 'NF<n>' (new faculty / to be announced) placeholder."""
    import re as _re
    used = set()
    for (name,) in db.session.query(Faculty.name).all():
        m = _re.fullmatch(r"\s*NF\s*(\d+)\s*", name or "", _re.I)
        if m:
            used.add(int(m.group(1)))
    n = 1
    while n in used:
        n += 1
    f = Faculty(name=f"NF{n}", faculty_type="placeholder",
                department="To be announced")
    db.session.add(f)
    db.session.flush()
    return f


def _move_all_classes(src, dst):
    """Give every class of `src` to `dst`, keeping the timetable as it is."""
    from backend.models import LockedBlock
    moved = 0
    for a in TeachingAssignment.query.filter_by(faculty_id=src.id).all():
        a.faculty_id = dst.id
        a.version = (a.version or 0) + 1
        moved += 1
    for lb in LockedBlock.query.filter_by(faculty_id=src.id).all():
        lb.faculty_id = dst.id
    return moved


@faculty_bp.route("/faculty/<int:fid>/replace-with-placeholder", methods=["POST"])
@require_role("admin", "coordinator")
def api_faculty_replace_with_placeholder(fid):
    """A teacher leaves: all their classes go to a new 'NF<n>' (to be
    announced) teacher in the same slots, so the timetable stays valid.
    With {"delete": true} the old teacher is then removed."""
    from backend.helpers import advisory_xact_lock
    advisory_xact_lock("schedule-write")
    f = db.session.get(Faculty, fid)
    if not f:
        raise ApiError("Faculty not found.", 404)
    data = _data()
    nf = _new_placeholder_teacher()
    moved = _move_all_classes(f, nf)
    deleted = bool(data.get("delete"))
    old_name = f.name
    if deleted:
        from backend.models import FacultyPreference
        FacultyPreference.query.filter_by(faculty_id=f.id).delete()
        db.session.delete(f)
    db.session.commit()
    msg = (f"{moved} class(es) of {old_name} moved to {nf.name} (to be announced); "
           "the timetable is unchanged.")
    if deleted:
        msg += f" {old_name} removed."
    return jsonify({"ok": True, "message": msg,
                    "placeholder": {"id": nf.id, "name": nf.name}, "moved": moved})


@faculty_bp.route("/assignments/<int:aid>/to-placeholder", methods=["POST"])
@require_role("admin", "coordinator")
def api_assignment_to_placeholder(aid):
    """Give one class to a to-be-announced teacher: a new NF<n>, or an
    existing placeholder ({"faculty_id": ...}, checked for clashes)."""
    from backend.helpers import advisory_xact_lock
    from backend import faculty_reassignment as fr_svc
    advisory_xact_lock("schedule-write")
    a = db.session.get(TeachingAssignment, aid)
    if not a:
        raise ApiError("Assignment not found.", 404)
    data = _data()
    target = data.get("faculty_id")
    old_name = a.faculty.name if a.faculty else "?"
    if target in (None, "", "new"):
        nf = _new_placeholder_teacher()
        a.faculty_id = nf.id
        a.version = (a.version or 0) + 1
        db.session.commit()
        name = nf.name
    else:
        try:
            a2, _res = fr_svc.reassign_faculty(db, aid, int(target),
                                               updated_by=getattr(getattr(g, "current_user", None), "id", None))
        except fr_svc.FacultyReassignmentError as exc:
            raise ApiError(str(exc), 409)
        db.session.commit()
        name = a2.faculty.name if a2.faculty else "?"
    return jsonify({"ok": True,
                    "message": f"Class moved from {old_name} to {name} (to be announced); "
                               "the timetable is unchanged."})


@faculty_bp.route("/faculty/<int:fid>/delete", methods=["POST"])
@require_role("admin", "coordinator")
def api_faculty_delete(fid):
    f = Faculty.query.get(fid)
    if not f:
        raise ApiError("Faculty not found.", 404)
    if TeachingAssignment.query.filter_by(faculty_id=fid).first():
        # Never orphan classes: they go to a placeholder teacher first.
        return _delete_with_handover(f)
    db.session.delete(f)
    db.session.commit()
    return jsonify({"ok": True, "message": "Faculty deleted."})


def _delete_with_handover(f):
    from backend.helpers import advisory_xact_lock
    from backend.models import FacultyPreference
    advisory_xact_lock("schedule-write")
    nf = _new_placeholder_teacher()
    moved = _move_all_classes(f, nf)
    name = f.name
    FacultyPreference.query.filter_by(faculty_id=f.id).delete()
    db.session.delete(f)
    db.session.commit()
    return jsonify({"ok": True, "message": f"{name} removed; their {moved} class(es) now "
                    f"belong to {nf.name} (to be announced) in the same slots."})


@faculty_bp.route("/faculty/<int:fid>/availability", methods=["POST"])
@require_role("admin", "coordinator")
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


@faculty_bp.route("/faculty/<int:fid>/preferences", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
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


@faculty_bp.route("/faculty/<int:fid>/preferences", methods=["POST"])
@require_role("admin", "coordinator")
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


@faculty_bp.route("/faculty/preferences/<int:pid>", methods=["POST"])
@require_role("admin", "coordinator")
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


@faculty_bp.route("/faculty/preferences/<int:pid>/delete", methods=["POST"])
@require_role("admin", "coordinator")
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

