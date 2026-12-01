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
                    unplaced_ok=None):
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
    if unplaced_ok:
        # Best-effort mode: leaving a session out costs more than the worst
        # possible placement of it (all secondary terms included), so the
        # optimum always places as many periods as physically fit, and only
        # then optimises compactness/preferences.
        worst = (num_periods + 1) * time_scale + 4
        for s_idx in unplaced_ok:
            sess = sessions[s_idx]
            penalty = worst * max(1, sess["length"]) * 4
            placed = sum(x[(s_idx, d, st, r)] for (d, st, r) in session_options[s_idx])
            objective_terms.append(penalty - penalty * placed if session_options[s_idx]
                                   else penalty)
    model.Minimize(sum(objective_terms))
