"""Soft objective helpers and hierarchical cost builder for CP-SAT."""
from backend.faculty_preferences import (
    faculty_time_penalty,
    normalize_faculty_preferences,
)


def normalize_preferred_rooms(preferred_theory_rooms, rooms):
    """Clean a section -> preferred-room side map for the solver.

    Keeps only {int section_id: int room_id} pairs whose room exists in
    `rooms`. Drops None values, unknown room ids (e.g. a room deleted
    after configuration), and non-integer junk. A dropped entry behaves
    exactly like no preference. Pure (no ORM/IO); never affects hard
    room validation, which stays in `compatible_rooms`.
    """
    known = set()
    for r in rooms or []:
        try:
            known.add(int(getattr(r, "id", None)))
        except (TypeError, ValueError):
            continue
    clean = {}
    for section_id, room_id in dict(preferred_theory_rooms or {}).items():
        try:
            sid, rid = int(section_id), int(room_id)
        except (TypeError, ValueError):
            continue
        if rid in known:
            clean[sid] = rid
    return clean


def preferred_room_penalty(session, room_id, preferred_theory_rooms):
    """Soft 0/1 penalty for one candidate placement (Phase 6I).

    Returns 0 when the candidate uses the session section's preferred
    theory room, 1 when the section maps to a *different* room, and 0
    for every session the preference must not touch: non-theory
    sessions, lab-group practicals, specialization sessions, sessions
    without a parseable section, and sections with no mapped preference
    (including a mapped-away incompatible room, which simply yields a
    uniform per-session constant that cannot change the optimum).
    Pure: operates on the session dict + room id only.
    """
    if not preferred_theory_rooms:
        return 0
    if session.get("session_type") != "theory":
        return 0
    group_key = session.get("group_key", "") or ""
    if not group_key.startswith("section:"):
        return 0
    try:
        section_id = int(group_key.split(":", 1)[1])
    except (ValueError, IndexError):
        return 0
    preferred = preferred_theory_rooms.get(section_id)
    if preferred is None:
        return 0
    try:
        if int(room_id) == int(preferred):
            return 0
    except (TypeError, ValueError):
        return 0
    return 1


def preferred_time_scale(num_sessions):
    """Start-period multiplier that keeps time-compactness strictly primary.

    Invariant: one start-period unit (worth `num_sessions + 1`) always
    outweighs every possible preferred-room improvement combined (at most
    `num_sessions`, since each session contributes at most penalty 1).
    """
    return (num_sessions or 0) + 1


def faculty_time_scale(num_sessions):
    """Start-period multiplier when faculty preferences are also active.

    Invariant: one start-period unit (worth `2 * num_sessions + 1`)
    always outweighs every possible secondary improvement combined (at
    most `2 * num_sessions`: each session contributes at most
    preferred-room penalty 1 plus faculty-preference penalty 1). So
    time-compactness still dominates exactly as before, while the two
    secondary categories arbitrate among time-equal alternatives on an
    equal footing — neither can systematically dominate the other
    (each is bounded by `num_sessions` total).
    """
    return 2 * (num_sessions or 0) + 1


def objective_time_scale(num_sessions, faculty_map):
    """Phase 6S: select the start-period multiplier for one solve.

    Returns `faculty_time_scale(num_sessions)` when at least one faculty
    preference survived normalization (an active secondary exists), else
    `preferred_time_scale(num_sessions)`. Keys on the *normalized* map so
    junk-only input keeps the tighter room-only scale. Pure; the
    dominance proofs live on the two scale helpers.
    """
    if faculty_map:
        return faculty_time_scale(num_sessions)
    return preferred_time_scale(num_sessions)


def placement_objective_cost(session, day, start, room_id, time_scale,
                             preferred_map, faculty_map):
    """Phase 6S: soft cost of one candidate placement in objective units.

    `start * time_scale` (primary: time-compactness) plus the two binary
    secondary penalties (preferred theory room, faculty preference).
    One unit of `start` always outweighs every achievable secondary
    improvement combined — see `preferred_time_scale` /
    `faculty_time_scale`. Pure: operates on the session dict + placement
    ints only; never affects domains or hard constraints.
    """
    return (start * time_scale
            + preferred_room_penalty(session, room_id, preferred_map)
            + faculty_time_penalty(session.get("faculty_id"), day, start,
                                   session["length"], faculty_map))



def build_objective(model, sessions, session_options, x, rooms, days,
                    num_periods, preferred_theory_rooms, faculty_preferences,
                    unplaced_ok=None, room_capacity=None, pack_rooms=False,
                    lunch_skips=None):
    preferred_map = normalize_preferred_rooms(preferred_theory_rooms, rooms)
    faculty_map = normalize_faculty_preferences(
        faculty_preferences, days, num_periods)
    time_scale = objective_time_scale(len(sessions), faculty_map)
    objective_terms = []
    for s_idx, sess in enumerate(sessions):
        for (d, start, r) in session_options[s_idx]:
            objective_terms.append(
                placement_objective_cost(sess, d, start, r, time_scale,
                                         preferred_map, faculty_map)
                * x[(s_idx, d, start, r)])
    # Upper bound of everything above (compactness + preferences).
    compact_bound = sum((num_periods + 1) * time_scale + 4 for _ in sessions) + 1
    # ---- Tier 2: room packing (above compactness) -------------------
    room_unit = 0
    room_bound = 0
    if pack_rooms:
        # Minimise how many rooms each room type / identical-room pool needs
        # at once (peak concurrent use). Rooms that ARE used then run full
        # days and surplus rooms stay entirely free. Small capacity
        # tie-break: prefer the smallest room that fits.
        room_unit = compact_bound
        occ = {}
        for s_idx, sess in enumerate(sessions):
            for (d, start, r) in session_options[s_idx]:
                var = x[(s_idx, d, start, r)]
                for p in range(start, start + sess["length"]):
                    occ.setdefault((r, d, p), []).append(var)
        by_room = {}
        for (r, d, p), vs in occ.items():
            by_room.setdefault(r, []).append(vs)
        cap_of = {getattr(rm, "id", None): getattr(rm, "capacity", 0) or 0 for rm in rooms or []}
        total_k = 0
        for r, slots in by_room.items():
            k = (room_capacity or {}).get(r, 1)
            total_k += k
            peak = model.NewIntVar(0, k, f"peak_room_{r}")
            for vs in slots:
                model.Add(sum(vs) <= peak)
            objective_terms.append((room_unit + min(cap_of.get(r, 0), 999)) * peak)
        room_bound = (room_unit + 1000) * (total_k + 1)

    # ---- Tier 3: lab rotation (above room packing) -------------------
    # When one lab group of a section is in a lab, its other groups should
    # be in (different) labs at the same time instead of idling — e.g. G1
    # does Networks Lab while G2 does DBMS Lab. Minimise the section-periods
    # blocked by labs; every group's lab hours are fixed, so this is
    # exactly maximising rotated, parallel labs.
    rot_terms = []
    children = {}
    for s_idx, sess in enumerate(sessions):
        parent = sess.get("parent_section_key")
        if parent and sess["session_type"] == "practical":
            children.setdefault(parent, set()).add(sess["group_key"])
    rot_sections = {k for k, v in children.items() if len(v) >= 2}
    if rot_sections:
        busy = {}
        for s_idx, sess in enumerate(sessions):
            parent = sess.get("parent_section_key")
            if parent not in rot_sections or sess["session_type"] != "practical":
                continue
            for (d, start, r) in session_options[s_idx]:
                for p in range(start, start + sess["length"]):
                    busy.setdefault((parent, d, p), []).append(x[(s_idx, d, start, r)])
        for key, vs in busy.items():
            if len(vs) == 1:
                rot_terms.append(vs[0])
                continue
            b = model.NewBoolVar(f"labblock_{key[0]}_{key[1]}_{key[2]}")
            for v in vs:
                model.AddImplication(v, b)
            rot_terms.append(b)
    rot_unit = (compact_bound + room_bound) if rot_terms else 0
    objective_terms.extend(rot_unit * t for t in rot_terms)
    # placing one session can add at most `length` blocked periods
    rot_session_max = rot_unit * 4

    # 'Preferred' lunch: a skipped lunch costs more than any compactness,
    # room-packing or lab-rotation gain, so lunch is only skipped when the
    # timetable can't fit otherwise.
    lunch_w = 0
    if lunch_skips:
        lunch_w = ((num_periods + 1) * time_scale + 4
                   + (2 * room_unit + 2000 if room_unit else 0) + rot_session_max) * 2
        objective_terms.extend(lunch_w * b for b in lunch_skips)
    if unplaced_ok:
        # Best-effort mode: leaving a session out costs more than anything
        # placing it could cost (it may open at most one more room, plus
        # its compactness/preferences), so the optimum always places as
        # many periods as physically fit, then packs rooms, then compacts.
        worst = ((num_periods + 1) * time_scale + 4
                 + (2 * room_unit + 2000 if room_unit else 0) + rot_session_max
                 + lunch_w * 4)
        for s_idx in unplaced_ok:
            sess = sessions[s_idx]
            penalty = worst * max(1, sess["length"]) * 4
            placed = sum(x[(s_idx, d, st, r)] for (d, st, r) in session_options[s_idx])
            objective_terms.append(penalty - penalty * placed if session_options[s_idx]
                                   else penalty)
    model.Minimize(sum(objective_terms))


# ---------------------------------------------------------------------------
# Balanced objective (default for real timetables)
# ---------------------------------------------------------------------------
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri")


def build_balanced_objective(model, sessions, session_options, x, rooms, days,
                             num_periods, preferred_theory_rooms, faculty_preferences,
                             unplaced_ok=None, lunch_skips=None, weights=None):
    """What a department wants from a week, as weighted costs:

    - Mon-Fri first: a period on Saturday/Sunday costs a lot, so those
      days are only used for what really can't fit in the week.
    - Students: every day they come in costs, and so does the length of
      their day (first to last class) — light classes come on fewer,
      fuller days and leave early instead of one lecture a day.
    - Teachers: the same, a little weaker (their breaks are hard rules).
    - Lunch (when 'where possible'): a skipped lunch costs more than any
      of the above, so it's only skipped when nothing else fits.
    - Lab groups rotate (G1 and G2 in labs at the same time).
    - Small tie-breaks: earlier starts, teacher time preferences.
    """
    w = dict(extra_day=300, sec_day=40, sec_span=8, fac_day=20, fac_span=3,
             lunch=150, rotation=4, start=1, fac_pref=6)
    w.update(weights or {})
    faculty_map = normalize_faculty_preferences(faculty_preferences, days, num_periods)
    terms = []
    # per-placement costs
    for s_idx, sess in enumerate(sessions):
        for (d, start, r) in session_options[s_idx]:
            c = w["start"] * start
            if d not in WEEKDAYS:
                c += w["extra_day"] * sess["length"]
            if faculty_map:
                c += w["fac_pref"] * faculty_time_penalty(
                    sess.get("faculty_id"), d, start, sess["length"], faculty_map)
            if c:
                terms.append(c * x[(s_idx, d, start, r)])

    # occupancy per student group (section incl. its lab groups) and teacher
    sec_occ, fac_occ, lab_occ = {}, {}, {}
    for s_idx, sess in enumerate(sessions):
        sec = sess.get("parent_section_key") or sess["group_key"]
        fac = sess.get("faculty_id")
        for (d, start, r) in session_options[s_idx]:
            v = x[(s_idx, d, start, r)]
            for p in range(start, start + sess["length"]):
                sec_occ.setdefault((sec, d), {}).setdefault(p, []).append(v)
                if fac is not None:
                    fac_occ.setdefault((fac, d), {}).setdefault(p, []).append(v)
                if sess.get("parent_section_key") and sess["session_type"] == "practical":
                    lab_occ.setdefault((sec, d, p), []).append(v)

    def busy_bool(vs, name):
        if len(vs) == 1:
            return vs[0]
        b = model.NewBoolVar(name)
        for v in vs:
            model.AddImplication(v, b)
        return b

    def day_shape(occ, w_day, w_span, tag):
        for i, ((key, d), by_p) in enumerate(occ.items()):
            active = model.NewBoolVar(f"{tag}act_{i}")
            first = model.NewIntVar(0, num_periods - 1, f"{tag}f_{i}")
            last = model.NewIntVar(0, num_periods - 1, f"{tag}l_{i}")
            model.Add(last >= first)
            for p, vs in by_p.items():
                b = busy_bool(vs, f"{tag}b_{i}_{p}")
                model.AddImplication(b, active)
                model.Add(first <= p).OnlyEnforceIf(b)
                model.Add(last >= p).OnlyEnforceIf(b)
            terms.append(w_day * active)
            terms.append(w_span * (last - first))

    day_shape(sec_occ, w["sec_day"], w["sec_span"], "s")
    day_shape(fac_occ, w["fac_day"], w["fac_span"], "t")

    # lab rotation: sections with 2+ lab groups, minimise lab-blocked periods
    groups = {}
    for sess in sessions:
        if sess.get("parent_section_key") and sess["session_type"] == "practical":
            groups.setdefault(sess["parent_section_key"], set()).add(sess["group_key"])
    for i, ((sec, d, p), vs) in enumerate(lab_occ.items()):
        if len(groups.get(sec, ())) >= 2:
            terms.append(w["rotation"] * busy_bool(vs, f"rot_{i}"))

    if lunch_skips:
        terms.extend(w["lunch"] * b for b in lunch_skips)
    if unplaced_ok:
        big = 20 * (w["extra_day"] + w["sec_day"] + w["fac_day"] + w["lunch"]) + 1000
        for s_idx in unplaced_ok:
            if session_options[s_idx]:
                placed = sum(x[(s_idx, d, st, r)] for (d, st, r) in session_options[s_idx])
                terms.append(big * sessions[s_idx]["length"] * (1 - placed))
    model.Minimize(sum(terms))
