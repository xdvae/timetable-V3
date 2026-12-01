"""Bulk data removal ("start fresh") used by the Settings danger zone and by
CSV imports in replace mode.

Scopes
------
timetable  generated/locked classes, locked blocks, specialization slots.
workload   timetable + teaching assignments, faculty (and their
           preferences), subjects, programs, enrollments, sections, lab
           groups, specializations. Rooms are kept.
rooms      timetable + locked blocks + rooms (sections' home rooms cleared).
all        everything above. Settings and user accounts are never touched.

Rows are deleted children-first so foreign keys never block, inside the
caller's transaction (nothing is committed here), under the same advisory
lock as every other timetable write so a concurrent edit or a finishing
generation can't interleave.
"""
from backend.models import (
    Enrollment, Faculty, FacultyPreference, LabGroup, LockedBlock, Program,
    Room, ScheduledClass, Section, SolverRun, Specialization,
    SpecializationMembership, SpecializationSlot, Subject, TeachingAssignment,
    db,
)

SCOPES = ("timetable", "workload", "rooms", "all")


class ResetBlocked(Exception):
    pass


def _delete(model):
    return db.session.query(model).delete(synchronize_session=False)


def reset_data(scope: str) -> dict:
    if scope not in SCOPES:
        raise ValueError(f"Unknown scope '{scope}'.")
    from backend.helpers import advisory_xact_lock
    advisory_xact_lock("schedule-write")
    running = SolverRun.query.filter(SolverRun.status.in_(["queued", "running"])).first()
    if running is not None:
        raise ResetBlocked("A timetable is being generated right now. Wait for it "
                           "to finish, then try again.")
    removed = {}
    # timetable layer (always)
    removed["classes"] = _delete(ScheduledClass)
    removed["locked_blocks"] = _delete(LockedBlock)
    removed["specialization_slots"] = _delete(SpecializationSlot)
    if scope in ("workload", "all"):
        removed["faculty_preferences"] = _delete(FacultyPreference)
        removed["specialization_memberships"] = _delete(SpecializationMembership)
        removed["assignments"] = _delete(TeachingAssignment)
        removed["specializations"] = _delete(Specialization)
        removed["lab_groups"] = _delete(LabGroup)
        removed["sections"] = _delete(Section)
        removed["subjects"] = _delete(Subject)
        removed["enrollments"] = _delete(Enrollment)
        removed["programs"] = _delete(Program)
        removed["faculty"] = _delete(Faculty)
    if scope in ("rooms", "all"):
        if scope == "rooms":
            db.session.query(Section).update(
                {Section.preferred_theory_room_id: None}, synchronize_session=False)
        removed["rooms"] = _delete(Room)
    db.session.flush()
    return {k: v for k, v in removed.items() if v}
