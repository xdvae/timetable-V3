"""Session expansion, room compatibility, and locked-occupancy helpers."""
from backend.schedule_rules import (
    check_room_compatible,
    valid_starts as rule_valid_starts,
)


def expand_sessions(assignments):
    """Turn TeachingAssignment rows into a flat list of session dicts."""
    sessions = []
    for a in assignments:
        remaining = a.periods_per_week
        block = a.block_length
        idx = 0
        # A lab group's students are a subset of their parent section's
        # students, so a practical session must never overlap with a
        # theory session for the WHOLE section it belongs to (they'd be
        # the same physical students in two places at once).
        parent_section_key = f"section:{a.lab_group.section_id}" if a.session_type == "practical" and a.lab_group else None
        while remaining > 0:
            length = block if remaining >= block else remaining
            sessions.append({
                "assignment_id": a.id,
                "faculty_id": a.faculty_id,
                "subject_id": a.subject_id,
                "session_type": a.session_type,
                "group_key": a.group_key(),
                "group_label": a.group_label(),
                "group_size": a.group_size(),
                "parent_section_key": parent_section_key,
                "length": length,
                "seq": idx,
            })
            remaining -= length
            idx += 1
    return sessions


def compatible_rooms(session, rooms):
    # Phase 6C: per-room legality delegates to schedule_rules
    # (H2 room capacity + H3 room type + H4 lab equipment). Order and
    # semantics are unchanged: rooms are returned in input order.
    out = []
    for r in rooms:
        if check_room_compatible(
            r.room_type, r.capacity, r.equipment_count,
            session["session_type"], session["group_size"],
            room_name=r.name, group_label=session["group_label"],
        ).ok:
            out.append(r)
    return out


def valid_starts(length, num_periods, break_after):
    """Start periods where a block of `length` fits without crossing the lunch break."""
    # Phase 6C: single definition now lives in schedule_rules (H10+H11).
    return rule_valid_starts(length, num_periods, break_after)



def _residual_assignments(assignments, locked_periods):
    """Copies of assignments with locked periods subtracted from demand.

    Returns (residual_list, skipped_ids). A fully-locked assignment
    (remaining == 0) is skipped: its locked ScheduledClass rows already
    cover it. Remaining > 0 keeps the original block_length (the tail
    session may be shorter, exactly like expand_sessions handles).
    """
    residual = []
    skipped = []
    for a in assignments:
        locked = locked_periods.get(getattr(a, "id", None), 0)
        if not locked:
            residual.append(a)
            continue
        ppw = getattr(a, "periods_per_week", 0) or 0
        remaining = ppw - locked
        if remaining < 0:
            return None, None  # caller reports infeasible
        if remaining == 0:
            skipped.append(getattr(a, "id", None))
            continue
        orig = a

        class _Residual:
            pass
        r = _Residual()
        r.id = orig.id
        r.faculty_id = orig.faculty_id
        r.subject_id = orig.subject_id
        r.session_type = orig.session_type
        r.section_id = getattr(orig, "section_id", None)
        r.lab_group_id = getattr(orig, "lab_group_id", None)
        r.periods_per_week = remaining
        r.block_length = orig.block_length
        r.lab_group = getattr(orig, "lab_group", None)
        # Phase 6F: preserve the specialization link on residual copies so
        # spec assignments stay on the spec path (group size comes from
        # membership totals, never from section size).
        r.specialization_id = getattr(orig, "specialization_id", None)
        r._orig = orig

        def _gk(self=orig):
            return orig.group_key()
        def _gl(self=orig):
            return orig.group_label()
        def _gs(self=orig):
            return orig.group_size()
        r.group_key = _gk
        r.group_label = _gl
        r.group_size = _gs
        # Keep attribute access compatible with spec expansion.
        try:
            r.specialization = getattr(orig, "specialization", None)
        except Exception:
            pass
        residual.append(r)
    return residual, skipped


def _is_spec_assignment(a):
    """Phase 6F: True when an assignment teaches a specialization."""
    try:
        return getattr(a, "specialization_id", None) is not None
    except Exception:
        return False


def _expand_spec_sessions(spec_assignments, spec_info):
    """Phase 6F: expand specialization assignments into session dicts.

    `spec_info`: {spec_id: {enrollment_id, section_ids, total_students,
    session_type, name}}. Assignments without membership (total 0 / no
    sections) produce no sessions (empty specialization during config).
    Returns (sessions, sessions_by_spec) where sessions is a flat list and
    sessions_by_spec maps spec_id -> list of session indexes into `sessions`
    in deterministic per-spec order (assignments sorted by id).
    """
    sessions = []
    by_spec = {}
    # Group assignments per spec in id order for deterministic indexing.
    per_spec = {}
    for a in spec_assignments or []:
        sid = getattr(a, "specialization_id", None)
        per_spec.setdefault(sid, []).append(a)
    for sid in sorted(per_spec, key=lambda x: (str(x))):
        info = (spec_info or {}).get(sid, {})
        total = info.get("total_students", 0) or 0
        section_ids = list(info.get("section_ids", []) or [])
        enrollment_id = info.get("enrollment_id")
        spec_name = info.get("name", str(sid))
        if not section_ids or total <= 0:
            by_spec[sid] = []
            continue
        assigns = sorted(per_spec[sid],
                         key=lambda x: getattr(x, "id", 0) or 0)
        idx_list = []
        for a in assigns:
            remaining = getattr(a, "periods_per_week", 0) or 0
            block = getattr(a, "block_length", 1) or 1
            seq = 0
            while remaining > 0:
                length = block if remaining >= block else remaining
                s_idx = len(sessions)
                # Faculty label for messages.
                try:
                    glabel = a.group_label()
                except Exception:
                    glabel = f"SPEC:{spec_name}"
                sessions.append({
                    "assignment_id": getattr(a, "id", None),
                    "spec_id": sid,
                    "enrollment_id": enrollment_id,
                    "faculty_id": getattr(a, "faculty_id", None),
                    "subject_id": getattr(a, "subject_id", None),
                    "session_type": getattr(a, "session_type", "theory"),
                    "length": length,
                    "seq": seq,
                    "spec_index": len(idx_list),
                    "group_key": f"specialization:{sid}",
                    "group_label": glabel,
                    "group_size": total,
                    "section_ids": list(section_ids),
                    "total_students": total,
                    "spec_name": spec_name,
                })
                idx_list.append(s_idx)
                remaining -= length
                seq += 1
        by_spec[sid] = idx_list
    return sessions, by_spec


def _locked_occupancy(locked_placements):
    """Fixed cell sets for locked blocks (pre-solve occupancy)."""
    room, fac, group, parent_fp, theory = set(), set(), set(), set(), set()
    for lb in locked_placements or []:
        day = lb["day"]
        for p in range(lb["start_period"], lb["start_period"] + lb["length"]):
            if lb.get("room_id") is not None:
                room.add((lb["room_id"], day, p))
            if lb.get("faculty_id") is not None:
                fac.add((lb["faculty_id"], day, p))
            if lb.get("group_key"):
                group.add((lb["group_key"], day, p))
            if lb.get("parent_section_key"):
                # Mirror schedule_validator's "__parent__:" footprint: a
                # locked lab practical blocks whole-section theory there.
                parent_fp.add((f"__parent__:{lb['parent_section_key']}", day, p))
            if lb.get("session_type") == "theory" and lb.get("group_key"):
                theory.add((lb["group_key"], day, p))
    return room, fac, group, parent_fp, theory

