"""
Shared timetable helpers — presentation-agnostic business logic used by both
the Flask routes in app.py (export/download pages) and the JSON API layer in
api_routes.py.

Relocated verbatim from app.py during the Jinja retirement (Phase 5B) so the
API no longer imports through the Jinja route module. Behavior is unchanged:
same signatures, same queries, same output.
"""
from flask import abort
import uuid

from backend.models import (db, Config, Room, Faculty, Section, LabGroup,
                            TeachingAssignment, ScheduledClass)


class StaleVersionError(Exception):
    """Raised when an optimistic-locking version check fails (409 Conflict)."""

    def __init__(self, message, *, expected_version, current_version):
        super().__init__(message)
        self.message = message
        self.expected_version = expected_version
        self.current_version = current_version


def parse_uuid_or_none(value):
    """Return canonical UUID string if valid, else None (safe for db.Uuid columns)."""
    if value is None:
        return None
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return None


def verify_expected_version(obj, expected_version, entity_label="record"):
    """Raise StaleVersionError if expected_version is provided and stale."""
    if expected_version is None or obj is None:
        return
    current = int(getattr(obj, "version", 1) or 1)
    try:
        expected = int(expected_version)
    except (TypeError, ValueError):
        raise StaleVersionError(
            f"Invalid version for {entity_label}. Refresh and try again.",
            expected_version=expected_version,
            current_version=current,
        )
    if expected != current:
        raise StaleVersionError(
            f"This {entity_label} was modified by another user. Refresh and try again.",
            expected_version=expected,
            current_version=current,
        )


def bump_version_and_audit(obj, updated_by=None):
    """Increment optimistic-locking version and record updated_by UUID."""
    obj.version = int(getattr(obj, "version", 1) or 1) + 1
    obj.updated_by = parse_uuid_or_none(updated_by)


def get_config():
    return Config.query.first()


def split_evenly(total, n):
    base = total // n
    rem = total % n
    sizes = [base + 1] * rem + [base] * (n - rem)
    return sizes


def letters():
    import string
    for c in string.ascii_uppercase:
        yield c


def _cfg_days_periods():
    cfg = get_config()
    return cfg, cfg.day_list(), cfg.period_list()


def cell_text_plain(sc):
    a = sc.assignment
    subj = a.subject.name if a.subject else "?"
    fac = a.faculty.name if a.faculty else "?"
    room = sc.room.name if sc.room else "?"
    group = a.group_label()
    kind = "Lab" if a.session_type == "practical" else "Th"
    return f"{subj} ({kind}) - {fac} - {group} - Room {room}"


def get_view_classes(view, obj_id):
    q = ScheduledClass.query.join(TeachingAssignment)
    if view == "section":
        # A regular class also sees the electives its students go to
        # (electives of the same program+year), so the whole week is in
        # one view.
        ids = [obj_id]
        sec = db.session.get(Section, obj_id)
        if sec is not None and not getattr(sec, "is_elective", False):
            ids += [s.id for s in Section.query.filter_by(
                enrollment_id=sec.enrollment_id, is_elective=True).all()]
        q = q.filter(
            (TeachingAssignment.section_id.in_(ids)) |
            (TeachingAssignment.lab_group_id.in_(
                db.session.query(LabGroup.id).filter(LabGroup.section_id.in_(ids))
            ))
        )
    elif view == "faculty":
        q = q.filter(TeachingAssignment.faculty_id == obj_id)
    elif view == "room":
        q = q.filter(ScheduledClass.room_id == obj_id)
    else:
        abort(404)
    return q.all()


def view_title(view, obj_id):
    if view == "section":
        obj = Section.query.get_or_404(obj_id)
        return f"Timetable — {obj.name}"
    if view == "faculty":
        obj = Faculty.query.get_or_404(obj_id)
        return f"Timetable — {obj.name}"
    if view == "room":
        obj = Room.query.get_or_404(obj_id)
        return f"Timetable — Room {obj.name}"
    abort(404)


def advisory_xact_lock(name: str) -> None:
    """Serialize a critical section across workers/instances (PostgreSQL).

    Takes a transaction-scoped advisory lock keyed by ``name``; it is
    released automatically at COMMIT/ROLLBACK, so it can never leak or
    deadlock across requests. No-op on SQLite (tests/single process).
    """
    import zlib
    from sqlalchemy import text
    from backend.models import db
    if db.engine.dialect.name != "postgresql":
        return
    key = zlib.crc32(name.encode("utf-8")) & 0x7FFFFFFF
    db.session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key})
    # Anything read before the lock may be stale now: force fresh reads so
    # version checks and conflict validation see the latest committed rows.
    db.session.expire_all()
