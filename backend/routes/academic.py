"""Domain routes: academic."""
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
from backend.helpers import letters, split_evenly

academic_bp = Blueprint("academic", __name__, url_prefix="/api")
register_blueprint_error_handlers(academic_bp)


@academic_bp.route("/programs", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
def api_programs():
    programs = Program.query.order_by(Program.name).all()
    return jsonify({"programs": [{"id": p.id, "name": p.name,
                                  "department": p.department} for p in programs]})


@academic_bp.route("/enrollments", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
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


@academic_bp.route("/enrollments/<int:eid>/sections", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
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


@academic_bp.route("/sections/<int:sid>/preferred-room", methods=["POST"])
@require_role("admin", "coordinator")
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


@academic_bp.route("/subjects", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
def api_subjects():
    subjects = Subject.query.all()
    enrollments = Enrollment.query.all()
    labs = _labs_per_week_map()
    group_counts = dict(db.session.query(TeachingAssignment.subject_id, func.count())
                        .filter(TeachingAssignment.session_type == "practical")
                        .group_by(TeachingAssignment.subject_id).all())
    return jsonify({
        "subjects": [{"id": s.id, "code": s.code, "name": s.name,
                      "enrollment_id": s.enrollment_id,
                      "program_name": s.enrollment.program.name if s.enrollment and s.enrollment.program else "?",
                      "year_label": s.enrollment.year_label if s.enrollment else "?",
                      "credits": s.credits,
                      "theory_hours_per_week": s.theory_hours_per_week,
                      "practical_hours_per_week": s.practical_hours_per_week,
                      "practical_block_length": s.practical_block_length,
                      "is_lab": s.id in labs or bool(s.practical_hours_per_week),
                      "labs_per_week": labs.get(s.id) or _subject_default_labs(s),
                      "lab_groups": group_counts.get(s.id, 0)}
                     for s in subjects],
        "enrollments": [{"id": e.id,
                         "program_name": e.program.name if e.program else "?",
                         "year_label": e.year_label} for e in enrollments],
    })


LAB_LENGTH = 2  # a lab is one 2-hour session


def _labs_per_week_map():
    """subject_id -> labs per week per group (most common across groups)."""
    from collections import Counter
    per = {}
    for a in TeachingAssignment.query.filter_by(session_type="practical").all():
        bl = a.block_length or LAB_LENGTH
        per.setdefault(a.subject_id, Counter())[max(1, a.periods_per_week // max(1, bl))] += 1
    return {sid: c.most_common(1)[0][0] for sid, c in per.items()}


def _subject_default_labs(s):
    if s.practical_hours_per_week:
        return max(1, s.practical_hours_per_week // (s.practical_block_length or LAB_LENGTH))
    return None


@academic_bp.route("/subjects/<int:sid>/labs", methods=["POST"])
@require_role("admin", "coordinator")
def api_subject_set_labs(sid):
    """Set how many 2-hour labs each lab group has per week for a lab subject.

    Applies to every lab group's practical assignment of this subject (each
    group gets its own sessions) and becomes the default for new ones.
    """
    s = db.session.get(Subject, sid)
    if s is None:
        raise ApiError("Subject not found.", 404)
    data = _data()
    try:
        n = int(data.get("labs_per_week"))
    except (TypeError, ValueError):
        raise ApiError("Labs per week must be a whole number.", 422,
                       {"labs_per_week": "Enter a whole number."})
    from backend.models import Config
    cfg = Config.query.first()
    max_days = len(cfg.day_list()) if cfg else 6
    if not (1 <= n <= max_days):
        raise ApiError(f"Labs per week must be between 1 and {max_days} "
                       f"(at most one lab of a subject per group per day).", 422,
                       {"labs_per_week": f"Between 1 and {max_days}."})
    rows = TeachingAssignment.query.filter_by(subject_id=sid,
                                              session_type="practical").all()
    if not rows and not s.practical_hours_per_week:
        raise ApiError("This isn't a lab subject (it has no lab groups assigned).", 422,
                       {"labs_per_week": "Only lab subjects have labs."})
    from backend.helpers import advisory_xact_lock
    advisory_xact_lock("schedule-write")
    for a in rows:
        a.periods_per_week = n * LAB_LENGTH
        a.block_length = LAB_LENGTH
        a.version = (a.version or 1) + 1
    s.practical_hours_per_week = n * LAB_LENGTH
    s.practical_block_length = LAB_LENGTH
    db.session.commit()
    groups = len(rows)
    return jsonify({"ok": True, "labs_per_week": n,
                    "message": (f"'{s.name}': {n} lab{'s' if n != 1 else ''} per week "
                                f"for each of {groups} lab group{'s' if groups != 1 else ''}. "
                                f"Generate the timetable again to apply.")})


@academic_bp.route("/assignments", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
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
        "subjects": [{"id": s.id, "name": s.name,
                      "program_name": s.enrollment.program.name if s.enrollment and s.enrollment.program else "?",
                      "year_label": s.enrollment.year_label if s.enrollment else "?",
                      "theory_hours_per_week": s.theory_hours_per_week,
                      "practical_hours_per_week": s.practical_hours_per_week,
                      "practical_block_length": s.practical_block_length}
                     for s in subjects],
        "sections": [{"id": s.id, "name": s.name,
                       "student_count": s.student_count,
                       "preferred_theory_room_id":
                           s.preferred_theory_room_id} for s in sections],
        "lab_groups": [{"id": lg.id, "name": lg.name,
                        "student_count": lg.student_count} for lg in lab_groups],
        "faculty_load": loads,
        "subjects_json": {s.id: {"theory": s.theory_hours_per_week,
                                 "practical": s.practical_hours_per_week,
                                 "block": s.practical_block_length or 2}
                          for s in subjects},
    })


@academic_bp.route("/overview", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
def api_overview():
    # Bulk-load every table once and group in Python: the previous
    # per-section / per-faculty queries cost ~140 DB round-trips.
    from collections import defaultdict
    enrollments = Enrollment.query.order_by(Enrollment.id).all()
    faculty = Faculty.query.order_by(Faculty.name).all()
    loads = _faculty_load_map()
    sections_by_enr = defaultdict(list)
    for s in Section.query.order_by(Section.id).all():
        sections_by_enr[s.enrollment_id].append(s)
    groups_by_sec = defaultdict(list)
    for lg in LabGroup.query.order_by(LabGroup.id).all():
        groups_by_sec[lg.section_id].append(lg)
    assignments_by_fac = defaultdict(list)
    for a in TeachingAssignment.query.order_by(TeachingAssignment.id).all():
        assignments_by_fac[a.faculty_id].append(a)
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
                               for lg in groups_by_sec.get(s.id, [])],
            } for s in sections_by_enr.get(e.id, [])],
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
            } for a in assignments_by_fac.get(f.id, [])],
        } for f in faculty],
    })


@academic_bp.route("/programs", methods=["POST"])
@require_role("admin", "coordinator")
def api_program_create():
    data = _data()
    p = Program(name=_require_str(data, "name"),
                department=data.get("department", ""))
    db.session.add(p)
    db.session.commit()
    return jsonify({"ok": True, "message": f"Program '{p.name}' added.",
                    "program": {"id": p.id, "name": p.name,
                                "department": p.department}}), 201


@academic_bp.route("/programs/<int:pid>/delete", methods=["POST"])
@require_role("admin", "coordinator")
def api_program_delete(pid):
    p = Program.query.get(pid)
    if not p:
        raise ApiError("Program not found.", 404)
    db.session.delete(p)
    db.session.commit()
    return jsonify({"ok": True, "message": "Program deleted."})


@academic_bp.route("/enrollments", methods=["POST"])
@require_role("admin", "coordinator")
def api_enrollment_create():
    # Same auto-generation as the Jinja enrollments form (sections split
    # evenly, letters A.., lab groups per section). Reuses helpers.split_evenly.
    from backend.helpers import split_evenly, letters
    data = _data()
    cfg = _get_config()
    program_id = _required_int(data, "program_id")
    year_label = _require_str(data, "year_label")
    total_students = _required_int(data, "total_students")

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


@academic_bp.route("/enrollments/<int:eid>/delete", methods=["POST"])
@require_role("admin", "coordinator")
def api_enrollment_delete(eid):
    e = Enrollment.query.get(eid)
    if not e:
        raise ApiError("Enrollment not found.", 404)
    db.session.delete(e)
    db.session.commit()
    return jsonify({"ok": True,
                    "message": "Enrollment (and its sections/lab groups) deleted."})


@academic_bp.route("/subjects", methods=["POST"])
@require_role("admin", "coordinator")
def api_subject_create():
    # Same blank-means-None numeric handling as the Jinja subjects form.
    data = _data()
    credits_raw = data.get("credits", "")
    try:
        credits = int(credits_raw or 0) or None
    except (TypeError, ValueError):
        raise ApiError("Invalid input.", 422, {"credits": "Must be a whole number."})
    s = Subject(code=data.get("code", ""),
                name=_require_str(data, "name"),
                enrollment_id=_required_int(data, "enrollment_id"),
                credits=credits,
                theory_hours_per_week=_optional_int(data, "theory_hours_per_week"),
                practical_hours_per_week=_optional_int(data, "practical_hours_per_week"),
                practical_block_length=_optional_int(data, "practical_block_length", default=2))
    db.session.add(s)
    db.session.commit()
    return jsonify({"ok": True, "message": f"Subject '{s.name}' added.",
                    "subject": {"id": s.id, "code": s.code, "name": s.name}}), 201


@academic_bp.route("/subjects/<int:sid>/delete", methods=["POST"])
@require_role("admin", "coordinator")
def api_subject_delete(sid):
    s = Subject.query.get(sid)
    if not s:
        raise ApiError("Subject not found.", 404)
    db.session.delete(s)
    db.session.commit()
    return jsonify({"ok": True, "message": "Subject deleted."})


@academic_bp.route("/assignments", methods=["POST"])
@require_role("admin", "coordinator")
def api_assignment_create():
    # Same block-length rule, load accounting, and messages as the Jinja form.
    # Phase 6F: when specialization_id is provided, the assignment teaches
    # one specialization (cross-section group); section/lab stay NULL and
    # the subject must belong to the specialization's enrollment/cohort.
    data = _data()
    session_type = _require_str(data, "session_type")
    faculty_id = _required_int(data, "faculty_id")
    periods_per_week = _required_int(data, "periods_per_week")
    block_length = _required_int(data, "block_length")

    if block_length < 1 or block_length > periods_per_week:
        message = (f"Block length ({block_length}) can't exceed periods/week "
                   f"({periods_per_week}).")
        raise ApiError(message, 422, {"block_length": message})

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

    if session_type == "theory":
        a = TeachingAssignment(
            faculty_id=faculty_id, subject_id=_required_int(data, "subject_id"),
            session_type="theory", section_id=_required_int(data, "section_id"),
            periods_per_week=periods_per_week, block_length=block_length)
    else:
        a = TeachingAssignment(
            faculty_id=faculty_id, subject_id=_required_int(data, "subject_id"),
            session_type="practical",
            lab_group_id=_required_int(data, "lab_group_id"),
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
    notice = _duplicate_teacher_notice(a)
    if notice:
        message += " " + notice
    return jsonify({"ok": True, "message": message, "category": category,
                    "notice": notice,
                    "assignment": {"id": a.id, "group": a.group_label()},
                    "faculty_load": {"before": prior_total, "after": new_total}}), 201


def _duplicate_teacher_notice(assignment):
    """v8 notice: the subject is already taught by a different teacher
    elsewhere (informational only — e.g. section A and B with different
    teachers is often intended)."""
    others = (db.session.query(Faculty.name)
              .join(TeachingAssignment, TeachingAssignment.faculty_id == Faculty.id)
              .filter(TeachingAssignment.subject_id == assignment.subject_id,
                      TeachingAssignment.faculty_id != assignment.faculty_id)
              .distinct().order_by(Faculty.name).all())
    names = [n for (n,) in others]
    if not names:
        return None
    subj = assignment.subject.name if assignment.subject else "This subject"
    shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    return f"ℹ {subj} is also taught by {shown}. That's fine if intended (e.g. different sections)."


@academic_bp.route("/assignments/<int:aid>/delete", methods=["POST"])
@require_role("admin", "coordinator")
def api_assignment_delete(aid):
    a = TeachingAssignment.query.get(aid)
    if not a:
        raise ApiError("Assignment not found.", 404)
    db.session.delete(a)
    db.session.commit()
    return jsonify({"ok": True, "message": "Assignment deleted."})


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
            "block_length": a.block_length,
            "version": getattr(a, "version", 1),
            "updated_by": str(a.updated_by) if getattr(a, "updated_by", None) else None}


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


@academic_bp.route("/assignments/<int:aid>/validate-reassign", methods=["POST"])
@require_role("admin", "coordinator")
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


@academic_bp.route("/assignments/<int:aid>/reassign", methods=["POST"])
@require_role("admin", "coordinator")
def api_reassign_assignment(aid):
    """REASSIGN: atomically change one assignment's faculty (no schedule
    regeneration; placements preserved). On failure nothing is modified.
    """
    from backend import faculty_reassignment as fr_svc
    data = _data()
    faculty_id = _required_int(data, "faculty_id")
    updated_by = getattr(getattr(g, "current_user", None), "id", None)
    try:
        assignment, result = fr_svc.reassign_faculty(
            db, aid, faculty_id,
            expected_version=data.get("version"),
            updated_by=updated_by)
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


@academic_bp.route("/assignments/validate-swap", methods=["POST"])
@require_role("admin", "coordinator")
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


@academic_bp.route("/assignments/swap", methods=["POST"])
@require_role("admin", "coordinator")
def api_swap_assignments():
    """SWAP: atomically exchange two assignments' faculties (placements
    preserved). On failure nothing is modified — never half-swapped.
    """
    from backend import faculty_swaps as fs_svc
    data = _data()
    a_id = _required_int(data, "assignment_a_id")
    b_id = _required_int(data, "assignment_b_id")
    updated_by = getattr(getattr(g, "current_user", None), "id", None)
    try:
        assignment_a, assignment_b, result = fs_svc.swap_faculty(
            db, a_id, b_id,
            expected_version_a=data.get("version_a"),
            expected_version_b=data.get("version_b"),
            updated_by=updated_by)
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

