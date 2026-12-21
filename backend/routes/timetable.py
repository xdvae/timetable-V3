"""Domain routes: timetable."""
from flask import current_app, Blueprint, g, jsonify, request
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
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
import uuid
from backend import api_routes as api_facade
from backend import helpers as _helpers

timetable_bp = Blueprint("timetable", __name__, url_prefix="/api")
register_blueprint_error_handlers(timetable_bp)


@timetable_bp.route("/timetable", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
def api_timetable_home():
    return jsonify({
        "sections": [{"id": s.id, "name": s.name} for s in Section.query.all()],
        "faculty": [{"id": f.id, "name": f.name}
                    for f in Faculty.query.order_by(Faculty.name).all()],
        "rooms": [{"id": r.id, "name": r.name} for r in Room.query.order_by(Room.name).all()],
        "has_schedule": ScheduledClass.query.count() > 0,
    })


@timetable_bp.route("/timetable/<view>/<int:obj_id>", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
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


@timetable_bp.route("/timetable/free", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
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
               "break_after": cfg.effective_break_after(),
               "has_schedule": has_schedule}
    if not has_schedule:
        payload["warning"] = ("No timetable has been generated yet — everyone will show "
                              "as free. Generate one first.")
    return jsonify(payload)


_SOLVER_EXECUTOR = ThreadPoolExecutor(max_workers=1)
# Background generation jobs (each waits on the single solver executor, so
# at most one CP-SAT solve runs per process; the DB lock covers processes).
_GENERATION_THREADS = ThreadPoolExecutor(max_workers=2)


def _solver_time_limit():
    import os
    try:
        return max(5, min(600, int(os.environ.get("SOLVER_TIME_LIMIT", "120"))))
    except ValueError:
        return 120


def _solver_run_json(run):
    return {
        "id": run.id,
        "status": run.status,
        "started_by": str(run.started_by) if run.started_by else None,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "error_message": run.error_message,
        "result": _parse_result(getattr(run, "result_json", None)),
    }


def _parse_result(raw):
    import json as _json
    if not raw:
        return None
    try:
        return _json.loads(raw)
    except ValueError:
        return None


@timetable_bp.route("/schedule/quick-fix", methods=["POST"])
@require_role("admin", "coordinator")
def api_schedule_quick_fix():
    """Apply one of the choices offered with a 'can't fit' problem."""
    data = request.get_json(silent=True) or {}
    action = data.get("action") or {}
    kind = action.get("type")
    cfg = Config.query.first()
    if kind == "add_rooms":
        rtype = "lab" if action.get("room_type") == "lab" else "theory"
        try:
            count = max(1, min(10, int(action.get("count", 1))))
            cap = max(1, min(500, int(action.get("capacity", 40))))
        except (TypeError, ValueError):
            raise ApiError("Invalid room request.", 422)
        names = {r.name for r in Room.query.all()}
        made, i = [], 1
        while len(made) < count:
            name = f"TBA{i}"
            i += 1
            if name in names:
                continue
            db.session.add(Room(name=name, room_type=rtype, capacity=cap,
                                equipment_count=cap if rtype == "lab" else None))
            made.append(name)
        db.session.commit()
        return jsonify({"ok": True, "message": f"Added placeholder {rtype} room(s): "
                        f"{', '.join(made)}. Generate the timetable again."})
    if kind == "set_max_consecutive":
        try:
            v = max(1, min(12, int(action.get("value"))))
        except (TypeError, ValueError):
            raise ApiError("Invalid value.", 422)
        cfg.max_consecutive_teaching = v
        db.session.commit()
        return jsonify({"ok": True, "message": f"Teachers may now teach {v} periods in a row. "
                        "Generate the timetable again."})
    if kind == "add_day":
        day = str(action.get("day") or "")
        order = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        if day not in order:
            raise ApiError("Invalid day.", 422)
        cur = cfg.day_list()
        if day not in cur:
            cfg.working_days = ",".join(d for d in order if d in cur or d == day)
            db.session.commit()
        return jsonify({"ok": True, "message": f"{day} is now a working day. "
                        "Generate the timetable again."})
    raise ApiError("Unknown fix.", 422)


@timetable_bp.route("/schedule/status", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
def api_schedule_status():
    latest = SolverRun.query.order_by(SolverRun.id.desc()).first()
    active = latest is not None and latest.status in ("queued", "running")
    return jsonify({
        "active": active,
        "run": _solver_run_json(latest) if latest else None,
    })


# --------------------------------------------------------------- generation
@timetable_bp.route("/schedule/run", methods=["POST"])
@require_role("admin", "coordinator")
def api_schedule_run():
    # Acquire DB-backed solver lock to prevent concurrent runs across workers.
    # The advisory lock makes check-then-insert atomic: two admins clicking
    # "Generate" at the same instant (even on different gunicorn workers or
    # instances) can no longer both pass the "no active run" check. It is
    # transaction-scoped, so the commit below releases it — it is never held
    # during the solve and cannot deadlock.
    from backend.helpers import advisory_xact_lock
    advisory_xact_lock("solver-run")
    # A run whose worker died (OOM, deploy, gunicorn timeout) is reclaimed
    # after 3 minutes instead of blocking generation for everyone.
    from backend.solver.safe_run import wall_time_limit
    cutoff = datetime.now(timezone.utc) - timedelta(
        seconds=wall_time_limit(_solver_time_limit()) + 300)
    active_run = SolverRun.query.filter(
        SolverRun.status.in_(["queued", "running"]),
    ).order_by(SolverRun.id.desc()).first()
    if active_run is not None:
        started_at = active_run.started_at
        if started_at is not None and started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=timezone.utc)
        if started_at is None or started_at >= cutoff:
            return error_contract.error_response(
                code=error_contract.SOLVER_BUSY,
                message="A schedule generation run is already in progress.",
                status=409,
                details={"solver_run_id": active_run.id},
            )
        active_run.status = "failed"
        active_run.finished_at = datetime.now(timezone.utc)
        active_run.error_message = "Timed out"

    run_record = SolverRun(
        status="running",
        started_by=parse_uuid_or_none(getattr(getattr(g, "current_user", None), "id", None)),
    )
    db.session.add(run_record)
    db.session.commit()

    # Invokes the EXISTING scheduler with the EXACT same inputs the Jinja
    # route uses (same time limit, same persistence semantics).
    # Phase 6E: locked interdepartment blocks enter the solver as fixed
    # pre-solve occupancy (never moved); on SUCCESS only non-locked rows
    # are replaced, on FAILURE the previous schedule is preserved untouched.
    cfg = _get_config()
    assignments = TeachingAssignment.query.all()
    rooms = Room.query.all()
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
    # Every regular class gets a home room automatically (v8 rule: its
    # theory always happens there); set ones are kept, new ones are saved
    # so they show on the Sections page and stay stable between runs.
    try:
        from backend.home_rooms import plan_home_rooms
        _secs = Section.query.all()
        _th = {}
        for a in assignments:
            if a.session_type == "theory" and a.section_id and not getattr(a, "specialization_id", None):
                _th[a.section_id] = _th.get(a.section_id, 0) + (a.periods_per_week or 0)
        if os.environ.get("AUTO_HOME_ROOMS", "1") != "0":
            for sid, rid in plan_home_rooms(_secs, _th, rooms,
                                            len(days) * len(periods)).items():
                sec = db.session.get(Section, sid)
                if sec is not None and sec.preferred_theory_room_id is None:
                    sec.preferred_theory_room_id = rid
            db.session.flush()
        preferred_theory_rooms = {
            s.id: s.preferred_theory_room_id
            for s in _secs
            if getattr(s, "preferred_theory_room_id", None) is not None
        }
    except Exception:
        current_app.logger.exception("home room planning failed")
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

    from types import SimpleNamespace

    def _owner_section(a):
        if getattr(a, "specialization_id", None) is not None:
            return None
        if a.session_type == "practical" and getattr(a, "lab_group", None) is not None:
            return a.lab_group.section
        return a.section

    def _snapshot_assignment(a):
        sz = a.group_size()
        lbl = a.group_label()
        key = a.group_key()
        owner = _owner_section(a)
        return SimpleNamespace(
            cohort_id=owner.enrollment_id if owner is not None else None,
            is_elective=bool(getattr(owner, "is_elective", False)) if owner is not None else False,
            id=a.id,
            faculty_id=a.faculty_id,
            subject_id=a.subject_id,
            session_type=a.session_type,
            section_id=a.section_id,
            lab_group_id=a.lab_group_id,
            periods_per_week=a.periods_per_week,
            block_length=a.block_length,
            specialization_id=getattr(a, "specialization_id", None),
            lab_group=SimpleNamespace(
                id=a.lab_group.id, name=a.lab_group.name,
                student_count=a.lab_group.student_count,
                section_id=a.lab_group.section_id,
            ) if getattr(a, "lab_group", None) is not None else None,
            group_size=lambda _sz=sz: _sz,
            group_label=lambda _lbl=lbl: _lbl,
            group_key=lambda _key=key: _key,
        )

    def _snapshot_room(r):
        return SimpleNamespace(
            id=r.id,
            name=r.name,
            room_type=r.room_type,
            capacity=r.capacity,
            equipment_count=r.equipment_count,
        )

    snap_assignments = [_snapshot_assignment(a) for a in assignments]
    snap_rooms = [_snapshot_room(r) for r in rooms]

    # Instant, explainable feasibility pre-check: if the data can't possibly
    # produce a timetable (too few rooms, overbooked teachers/sections), say
    # exactly why in milliseconds instead of running the solver to timeout.
    try:
        from backend.solver import precheck as _pc
        from backend.solver.variables import expand_sessions as _expand
        _plain = [a for a in snap_assignments
                  if getattr(a, "specialization_id", None) is None]
        _sessions = _expand(_plain)
        _pre_failures = _pc.run_precheck(
            _sessions, snap_rooms, faculty_unavail,
            {f.id: f.name for f in Faculty.query.all()},
            {f"section:{s.id}": s.name for s in Section.query.all()},
            days, len(periods),
            cfg.effective_break_after(),
            cfg.max_consecutive_teaching,
            lunch_window=[] if cfg.lunch_is_soft() else cfg.lunch_window_list())
    except Exception:  # never let the pre-check itself block generation
        current_app.logger.exception("schedule precheck crashed")
        _pre_failures = []
    import os as _os0
    import sys as _sys0
    # Only a complete timetable is saved unless best-effort is switched on
    # (SOLVER_BEST_EFFORT=1 saves partial timetables with a list of gaps).
    best_effort = (_os0.environ.get("SOLVER_BEST_EFFORT", "0") == "1"
                   and not current_app.config.get("TESTING", False)
                   and "pytest" not in _sys0.modules)
    if _pre_failures and not best_effort:
        summary = _pc.summarize(_pre_failures)
        run_record.status = "failed"
        run_record.finished_at = datetime.now(timezone.utc)
        run_record.error_message = summary[:500]
        db.session.commit()
        _details = {"reason": summary, "precheck": True,
                    "problems": len(_pre_failures)}
        if locked_ids:
            _details["locked_block_ids"] = locked_ids
        raise ApiError(summary, 422, code="SCHEDULING_INFEASIBLE",
                       details=_details, failures=_pre_failures[:50])
    _assign_spec = {a.id: getattr(a, "specialization_id", None)
                    for a in snap_assignments}
    # End the read transaction before the (long) solve so no connection sits
    # "idle in transaction" holding locks for 30s.
    db.session.commit()

    run_record_id = run_record.id
    solve_args = dict(
        assignments=snap_assignments, rooms=snap_rooms,
        faculty_unavailable=faculty_unavail, days=days,
        num_periods=len(periods),
        break_after=cfg.effective_break_after(),
        max_consecutive=cfg.max_consecutive_teaching,
        time_limit_seconds=_solver_time_limit(),
        locked_placements=locked_placements,
        specialization_data=specialization_data,
        preferred_theory_rooms=preferred_theory_rooms,
        faculty_preferences=faculty_pref_rows,
        lunch_window=cfg.lunch_window_list(),
        lunch_soft=cfg.lunch_is_soft(),
        objective_style=os.environ.get("SOLVER_OBJECTIVE", "balanced"),
        allow_unplaced=best_effort,
    )
    explanations = _pre_failures if best_effort else []
    import os as _os
    import sys as _sys
    _testing = (current_app.config.get("TESTING", False)
                or "pytest" in _sys.modules
                or _os.environ.get("TESTING", "").strip().lower() in ("1", "true", "yes"))
    run_async = not _testing and request.args.get("sync") != "1"
    if not run_async:
        return _solve_and_finish(run_record_id, solve_args, locked_ids, _assign_spec,
                                 explanations)

    # Background generation: the HTTP request returns immediately (no proxy
    # or gunicorn timeout can kill a long solve) and the client polls
    # /api/schedule/status, which reports the stored result or failures.
    app_obj = current_app._get_current_object()

    def _job():
        with app_obj.app_context():
            try:
                resp = _solve_and_finish(run_record_id, solve_args, locked_ids,
                                         _assign_spec, explanations)
                payload = resp.get_json() if hasattr(resp, "get_json") else None
                _store_run_result(run_record_id, payload or {"ok": True})
            except ApiError as err:
                _store_run_result(run_record_id, error_contract.error_payload(
                    code=err.code, message=err.message, status=err.status,
                    details=err.details, field_errors=err.field_errors,
                    failures=err.failures), failed=True)
            except Exception as exc:  # noqa: BLE001
                app_obj.logger.exception("background schedule generation failed")
                _store_run_result(run_record_id, error_contract.error_payload(
                    code=error_contract.INTERNAL_ERROR,
                    message="Generation failed unexpectedly. Please try again.",
                    status=500), failed=True, error=str(exc))
            finally:
                db.session.remove()

    _GENERATION_THREADS.submit(_job)
    return jsonify({"ok": True, "async": True, "run_id": run_record_id,
                    "status": "running",
                    "message": "Timetable generation started.",
                    "time_limit_seconds": solve_args["time_limit_seconds"]}), 202


def _store_run_result(run_id, payload, failed=False, error=None):
    """Persist the outcome of a background run for /api/schedule/status."""
    import json as _json
    try:
        db.session.rollback()
        rec = db.session.get(SolverRun, run_id)
        if rec is None:
            return
        rec.result_json = _json.dumps(payload)[:200000]
        if failed and rec.status in ("queued", "running"):
            rec.status = "failed"
            rec.finished_at = datetime.now(timezone.utc)
            rec.error_message = ((payload or {}).get("error") or error or "failed")[:500]
        db.session.commit()
    except Exception:  # noqa: BLE001
        db.session.rollback()


def _solve_and_finish(run_record_id, solve_args, locked_ids, _assign_spec,
                      explanations=None):
    """Run the solver and persist the outcome. Returns a Flask response on
    success; raises ApiError on failure (the previous timetable is kept)."""
    def _fail_run(message):
        db.session.rollback()
        rec = db.session.get(SolverRun, run_record_id)
        if rec is not None:
            rec.status = "failed"
            rec.finished_at = datetime.now(timezone.utc)
            rec.error_message = (message or "failed")[:500]
            db.session.commit()

    try:
        from backend.solver.safe_run import run_safely
        future = _SOLVER_EXECUTOR.submit(run_safely, api_facade.run_scheduler, solve_args)
        status, placements, message = future.result()
    except Exception as exc:
        _fail_run(str(exc))
        raise
    run_record = db.session.get(SolverRun, run_record_id)

    if status in ("INFEASIBLE", "NO_SESSIONS", "UNKNOWN", "MODEL_INVALID"):
        run_record.status = "failed"
        run_record.finished_at = datetime.now(timezone.utc)
        run_record.error_message = (message or status)[:500]
        db.session.commit()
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
    extra = None
    if status == "PARTIAL":
        extra = _partial_summary(message or {}, placements, explanations or [])
    try:
        return _persist_placements(placements, run_id, status, run_record,
                                   locked_ids, _assign_spec, extra=extra)
    except Exception as exc:
        from sqlalchemy.exc import IntegrityError, OperationalError
        _fail_run(f"Could not save the generated timetable: {exc}")
        if isinstance(exc, (IntegrityError, OperationalError)):
            raise ApiError(
                "Data changed while the timetable was being generated "
                "(for example an assignment or room was deleted). Nothing "
                "was saved — please generate again.", 409,
                code=error_contract.CONFLICT)
        raise




def _partial_summary(info, placements, explanations):
    """Human-readable report of what a best-effort run could not place."""
    unplaced = info.get("unplaced") or []
    ids = [u["assignment_id"] for u in unplaced]
    rows = {a.id: a for a in TeachingAssignment.query.filter(
        TeachingAssignment.id.in_(ids)).all()} if ids else {}
    items = []
    for u in sorted(unplaced, key=lambda u: -u["missing_periods"]):
        a = rows.get(u["assignment_id"])
        subj = a.subject.name if a is not None and a.subject else "?"
        fac = a.faculty.name if a is not None and a.faculty else "?"
        group = a.group_label() if a is not None else "?"
        kind = "lab" if a is not None and a.session_type == "practical" else "theory"
        items.append({
            "code": "NOT_PLACED",
            "message": (f"{subj} ({kind}) — {group}, {fac}: "
                        f"{u['missing_periods']} of {u['required_periods']} periods/week not placed."),
            "details": {"assignment_id": u["assignment_id"],
                        "missing_periods": u["missing_periods"]},
        })
    missing = sum(u["missing_periods"] for u in unplaced)
    total = missing + sum(p["length"] for p in placements)
    reason = ("These couldn't fit with the current rooms, days and rules."
              if explanations else
              ("These couldn't fit with the current rooms, days and rules."
               if info.get("proven_best") else
               "The solver ran out of time before fitting these — generating again may place more."))
    return {
        "partial": True,
        "placed_periods": total - missing,
        "total_periods": total,
        "missing_periods": missing,
        "message": (f"Timetable generated: {total - missing} of {total} periods placed. "
                    f"{missing} couldn't be scheduled — see the list below. {reason}"),
        "failures": (list(explanations) + items)[:120],
    }


def _persist_placements(placements, run_id, status, run_record, locked_ids,
                        _assign_spec, extra=None):
    """Atomically replace non-locked classes with the new placements."""
    # Serialize concurrent writers of the schedule table (another worker's
    # run finishing at the same moment) for the duration of this txn.
    from backend.helpers import advisory_xact_lock
    advisory_xact_lock("schedule-write")
    # (The old "pre-6C" fallback rolled back — releasing the lock — and then
    # wiped *locked* classes too on any transient error. Every supported
    # schema has is_locked, so a failure here now aborts the save instead.)
    db.session.query(ScheduledClass).filter(
        ScheduledClass.is_locked.is_(False)).delete(synchronize_session=False)
    # Separate normal vs specialization placements (spec assignments carry
    # specialization_id; ScheduledClass stays the source of truth).
    try:
        from backend.models import SpecializationSlot
    except Exception:
        SpecializationSlot = None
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
    # Savepoint: on PostgreSQL a failed statement poisons the whole
    # transaction, so a pruning error must not take the new schedule with it.
    db.session.flush()
    try:
        with db.session.begin_nested():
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
    run_record.status = "completed"
    run_record.finished_at = datetime.now(timezone.utc)
    db.session.commit()
    payload = {"ok": True,
               "message": f"Timetable generated ({status}). {len(placements)} class blocks placed.",
               "status": status, "placements": len(placements), "run_id": run_id,
               "locked_preserved": len(locked_ids),
               "specializations_scheduled": len(_spec_slots_cache)}
    if extra:
        payload.update(extra)
    return jsonify(payload)


@timetable_bp.route("/schedule/classes", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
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
                    "break_after": cfg.effective_break_after() if cfg else None,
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
            "slot_id": sc.slot_id, "locked_block_id": sc.locked_block_id,
            "version": getattr(sc, "version", 1),
            "updated_by": str(sc.updated_by) if getattr(sc, "updated_by", None) else None}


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


@timetable_bp.route("/schedule/classes/<int:cid>/validate-move", methods=["POST"])
@require_role("admin", "coordinator")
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


@timetable_bp.route("/schedule/classes/<int:cid>/move", methods=["POST"])
@require_role("admin", "coordinator")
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
    updated_by = getattr(getattr(g, "current_user", None), "id", None)
    try:
        sc, result = me_svc.move_scheduled_class(
            db, cid, day=day, start_period=start_period, room_id=room_id,
            expected_version=data.get("version"),
            updated_by=updated_by)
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

