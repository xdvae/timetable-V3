"""CP-SAT solver orchestration and status mapping."""
import itertools
import os
import threading
import time
from ortools.sat.python import cp_model

from backend.schedule_rules import (
    check_block_geometry,
    check_break_geometry,
    check_day_known,
    check_faculty_consecutive,
    check_max_two_theory,
    check_room_compatible,
    is_faculty_available,
    max_run_length,
    overlap_count,
)

from backend.solver.variables import (
    _expand_spec_sessions,
    _is_spec_assignment,
    _locked_occupancy,
    _residual_assignments,
    compatible_rooms,
    expand_sessions,
    valid_starts,
)
from backend.solver.hard_constraints import apply_hard_constraints
from backend.solver.soft_objectives import build_objective


_MODE = threading.local()


def greedy_timetable(**kwargs):
    """Complete timetable from the greedy builder alone, or ("UNKNOWN", [], why).

    Uses a few MB and a couple of CPU-seconds, so it works on the smallest
    server. Same inputs/outputs as run_scheduler (room pooling included).
    """
    _MODE.greedy_only = True
    try:
        return run_scheduler(**kwargs)
    finally:
        _MODE.greedy_only = False


def run_scheduler(assignments, rooms, faculty_unavailable, days, num_periods,
                  break_after, max_consecutive, time_limit_seconds=30,
                  locked_placements=None, specialization_data=None,
                  preferred_theory_rooms=None, faculty_preferences=None,
                  lunch_window=None, allow_unplaced=False, lunch_soft=False,
                  objective_style="legacy"):
    """Solve with identical rooms pooled, then assign concrete rooms.

    Rooms that are interchangeable for every rule (same type, capacity and
    equipment, not locked, not anyone's preferred home room) are modelled as
    one pool with a capacity instead of N separate rooms. That removes the
    room-permutation symmetry that dominated the search (216k -> far fewer
    booleans on a real 25-room campus) without losing any timetable: blocks
    have fixed times, so a pool with k rooms can host any set of blocks that
    never exceeds k at once (interval partitioning), and the post-solve
    assignment below always succeeds. Set SOLVER_ROOM_POOLING=0 to disable.
    """
    if os.environ.get("SOLVER_ROOM_POOLING", "1") == "0" or not rooms:
        return _solve_phased(
            assignments, rooms, faculty_unavailable, days, num_periods,
            break_after, max_consecutive, time_limit_seconds,
            locked_placements, specialization_data, preferred_theory_rooms,
            faculty_preferences, lunch_window=lunch_window, lunch_soft=lunch_soft, objective_style=objective_style,
            allow_unplaced=allow_unplaced)
    pinned = {p.get("room_id") for p in (locked_placements or [])}
    pinned |= {rid for rid in (preferred_theory_rooms or {}).values() if rid is not None}
    pools = {}
    for r in rooms:
        key = (("single", r.id) if r.id in pinned
               else ("pool", r.room_type, r.capacity, r.equipment_count))
        pools.setdefault(key, []).append(r)
    reps = []
    members = {}
    for key, group in pools.items():
        group = sorted(group, key=lambda r: r.id)
        reps.append(group[0])
        members[group[0].id] = [r.id for r in group]
    rep_order = {r.id: i for i, r in enumerate(rooms)}
    reps.sort(key=lambda r: rep_order[r.id])
    capacity = {rid: len(ids) for rid, ids in members.items()}
    status, placements, message = _solve_phased(
        assignments, reps, faculty_unavailable, days, num_periods,
        break_after, max_consecutive, time_limit_seconds,
        locked_placements, specialization_data, preferred_theory_rooms,
        faculty_preferences, room_capacity=capacity, lunch_window=lunch_window, lunch_soft=lunch_soft, objective_style=objective_style,
        allow_unplaced=allow_unplaced)
    if status not in ("OPTIMAL", "FEASIBLE", "PARTIAL") or not placements:
        return status, placements, message
    # Interval partitioning per (pool, day): earliest start first, first
    # room free for the whole block. Optimal for intervals on a line.
    busy = set()
    by_pool_day = {}
    for i, pl in enumerate(placements):
        by_pool_day.setdefault((pl["room_id"], pl["day"]), []).append(i)
    for (rep_id, day), idxs in by_pool_day.items():
        ids = members.get(rep_id, [rep_id])
        idxs.sort(key=lambda i: (placements[i]["start_period"], -placements[i]["length"]))
        for i in idxs:
            pl = placements[i]
            span = range(pl["start_period"], pl["start_period"] + pl["length"])
            for rid in ids:
                if all((rid, day, p) not in busy for p in span):
                    pl["room_id"] = rid
                    busy.update((rid, day, p) for p in span)
                    break
            else:  # cannot happen when pool capacity held; stay safe
                return _solve_phased(
                    assignments, rooms, faculty_unavailable, days, num_periods,
                    break_after, max_consecutive, time_limit_seconds,
                    locked_placements, specialization_data,
                    preferred_theory_rooms, faculty_preferences,
                    lunch_window=lunch_window, lunch_soft=lunch_soft, objective_style=objective_style, allow_unplaced=allow_unplaced)
    return status, placements, message


def _memory_limit_bytes():
    """Memory this process may use: the container (cgroup) limit if any,
    else physical RAM. None when unknown."""
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            raw = open(path).read().strip()
            if raw.isdigit() and int(raw) < (1 << 50):
                return int(raw)
        except OSError:
            pass
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        return None


def _default_workers():
    """2 CP-SAT workers when memory allows (much faster on big, tight
    timetables), 1 on small servers (each worker needs ~250-400 MB)."""
    mem = _memory_limit_bytes()
    return 2 if mem is None or mem >= 1536 * 1024 * 1024 else 1


def _solve_phased(assignments, rooms, faculty_unavailable, days, num_periods,
                  break_after, max_consecutive, time_limit_seconds=30,
                  locked_placements=None, specialization_data=None,
                  preferred_theory_rooms=None, faculty_preferences=None,
                  room_capacity=None, lunch_window=None, allow_unplaced=False,
                  lunch_soft=False, objective_style="legacy"):
    """Complete timetable first, polish second.

    Phase 1 solves only the hard rules (no objective) — CP-SAT finds a
    valid full timetable quickly even on a single slow CPU. Phase 2 uses the
    remaining time to improve it (compact days, full rooms, lab rotation),
    starting from phase 1's answer; if phase 2 can't beat it in time, the
    phase-1 timetable is returned. Nice-to-haves can therefore never cost a
    complete timetable. SOLVER_PHASED=0 restores the single-shot solve.
    """
    common = dict(locked_placements=locked_placements,
                  specialization_data=specialization_data,
                  preferred_theory_rooms=preferred_theory_rooms,
                  faculty_preferences=faculty_preferences,
                  room_capacity=room_capacity, lunch_window=lunch_window, lunch_soft=lunch_soft, objective_style=objective_style)
    args = (assignments, rooms, faculty_unavailable, days, num_periods,
            break_after, max_consecutive)
    if os.environ.get("SOLVER_PHASED", "1") == "0":
        return _run_scheduler_core(*args, time_limit_seconds,
                                   allow_unplaced=allow_unplaced, **common)
    if getattr(_MODE, "greedy_only", False):
        weekdays = [d for d in days if d in ("Mon", "Tue", "Wed", "Thu", "Fri")]
        if objective_style == "balanced" and 0 < len(weekdays) < len(days):
            st, pl, msg = _run_scheduler_core(
                assignments, rooms, faculty_unavailable, weekdays, num_periods,
                break_after, max_consecutive, time_limit_seconds,
                objective_mode="greedy", **common)
            if st == "FEASIBLE":
                return st, pl, msg
        return _run_scheduler_core(*args, time_limit_seconds,
                                   objective_mode="greedy", **common)
    t0 = time.monotonic()
    left = lambda: time_limit_seconds - (time.monotonic() - t0)
    dbg = os.environ.get("SOLVER_DEBUG") == "1"
    choice = {}
    st1 = None
    weekdays = [d for d in days if d in ("Mon", "Tue", "Wed", "Thu", "Fri")]
    if objective_style == "balanced" and 0 < len(weekdays) < len(days) and not locked_placements:
        # Weekend/extra days are overflow only: first try to fit the whole
        # timetable Monday-Friday.
        st1, pl1, msg1 = _run_scheduler_core(
            assignments, rooms, faculty_unavailable, weekdays, num_periods,
            break_after, max_consecutive, max(5, time_limit_seconds * 0.4),
            allow_unplaced=False, objective_mode="none", choice_out=choice,
            stall_seconds=0, **common)
        if dbg:
            print(f"[phased] weekdays-only {st1} t={time.monotonic()-t0:.1f}s", flush=True)
        if st1 not in ("OPTIMAL", "FEASIBLE"):
            st1, choice = None, {}
    if st1 is None:
        # Extra days really are needed: use them as little as possible.
        extra_needed = objective_style == "balanced" and 0 < len(weekdays) < len(days)
        st1, pl1, msg1 = _run_scheduler_core(
            *args, max(5, left() * (0.6 if allow_unplaced else 0.85)) if not extra_needed
            else max(5, left() * 0.45), allow_unplaced=False,
            objective_mode="minextra" if extra_needed else "none", choice_out=choice,
            stall_seconds=None if extra_needed else 0, **common)
    if dbg:
        print(f"[phased] phase1 {st1} placed={len(pl1)} t={time.monotonic()-t0:.1f}s {msg1!s:.200}", flush=True)
    if st1 not in ("OPTIMAL", "FEASIBLE"):
        if st1 in ("NO_SESSIONS", "MODEL_INVALID") or not allow_unplaced:
            if st1 == "UNKNOWN" and left() > 5 and not allow_unplaced:
                return _run_scheduler_core(*args, left(), allow_unplaced=False,
                                           objective_mode="start", **common)
            return st1, pl1, msg1
        # Can't place everything: place as much as possible, then polish.
        choice = {}
        st1, pl1, msg1 = _run_scheduler_core(
            *args, max(5, left() * 0.7), allow_unplaced=True,
            objective_mode="place", choice_out=choice, **common)
        if dbg:
            print(f"[phased] place {st1} placed={len(pl1)} t={time.monotonic()-t0:.1f}s {msg1!s:.200}", flush=True)
        if st1 not in ("OPTIMAL", "FEASIBLE", "PARTIAL") or left() < 4:
            return st1, pl1, msg1
        st2, pl2, msg2 = _run_scheduler_core(
            *args, left(), allow_unplaced=True, objective_mode="full",
            hint_choice=choice, **common)
        if st2 in ("OPTIMAL", "FEASIBLE") or (
                st2 == "PARTIAL" and sum(p["length"] for p in pl2)
                >= sum(p["length"] for p in pl1)):
            return st2, pl2, msg2
        return st1, pl1, msg1
    if left() < 4:
        return "FEASIBLE", pl1, None
    st2, pl2, msg2 = _run_scheduler_core(
        *args, left(), allow_unplaced=False, objective_mode="full",
        hint_choice=choice, **common)
    if st2 in ("OPTIMAL", "FEASIBLE"):
        return st2, pl2, msg2
    return "FEASIBLE", pl1, None


def _run_scheduler_core(assignments, rooms, faculty_unavailable, days, num_periods,
                        break_after, max_consecutive, time_limit_seconds=30,
                        locked_placements=None, specialization_data=None,
                        preferred_theory_rooms=None, faculty_preferences=None,
                        room_capacity=None, lunch_window=None, lunch_soft=False,
                        objective_style="legacy",
                        allow_unplaced=False, objective_mode="full",
                        hint_choice=None, choice_out=None, stall_seconds=None):
    """
    faculty_unavailable: dict faculty_id -> set of "day:period" strings
    locked_placements: optional list of fixed dicts, each with
        {locked_block_id, assignment_id, day, start_period, length,
         room_id, faculty_id, session_type, group_key, parent_section_key}.
        They enter occupancy BEFORE solving: conflicting normal candidates
        are pruned and CP-SAT constraints count locked periods as constants.
        Locked rows are never moved, never re-emitted in `placements`.
    specialization_data: optional {spec_id: {enrollment_id, section_ids,
        total_students, session_type, name}} for Phase 6F synchronized
        cohorts. Spec assignments (TeachingAssignment.specialization_id set)
        expand via membership totals; empty specs (no sections/total 0)
        produce no sessions. Cohorts synchronize explicitly (equal day/start
        per session index); section occupancy counts once per cohort;
        HN1 counts spec theory once per section. When None/empty the
        encoding is identical to Phase 6E.
    preferred_theory_rooms: optional {section_id: room_id} home-room map
        (Phase 6I). Adds a strictly subordinate soft objective term that
        prefers a section's whole-section theory sessions in its mapped
        room. Never a constraint: candidate domains and every hard rule
        are unchanged, so feasibility is identical with or without the
        map. When None/empty the encoding (and optimum) is identical to
        the no-preference solver.
    faculty_preferences: optional iterable of duck-typed preference rows
        (Phase 6J: FacultyPreference ORM rows, dicts, or namespaces with
        faculty_id/kind/days/start_period/end_period/enabled). Only
        TIME_WINDOW and DAY_OFF_PREFERENCE rows survive normalization;
        each session placement violating its faculty's surviving prefs
        costs one soft penalty unit (binary per session, capped). Never
        a constraint: domains and hard rules are unchanged, so
        feasibility is identical with or without prefs. Specialization
        sessions score through their own faculty like any other session:
        cohort synchronization is enforced by hard equality constraints,
        so the penalty can only rank synchronized alternatives, never
        desynchronize them. Locked placements are constants (never
        variables) and are unaffected. When None/empty the model is
        identical to the Phase 6I solver (same scale, same optimum).
    Returns: (status_str, list_of_placements) where each placement is
             {assignment_id, seq, day, start_period, length, room_id}
             or (status_str, []) / (status_str, None) with a message on failure.
    """
    locked_placements = list(locked_placements or [])
    locked_ids = [lb.get("locked_block_id") for lb in locked_placements
                  if lb.get("locked_block_id") is not None]

    def _locked_infeasible(reason):
        suffix = (f" Locked block(s) {sorted(locked_ids)} make the schedule "
                  f"impossible: {reason}" if locked_ids else f" {reason}")
        return ("INFEASIBLE", [],
                "No valid timetable could be found with the current data and "
                "constraints. Try adding more rooms, relaxing faculty availability, "
                "or checking for faculty overloaded across too many sections."
                + suffix)

    # ---- Locked geometry / compatibility pre-check (re-validated here so
    # the solver never trusts unvalidated input) ----
    for lb in locked_placements:
        if not check_day_known(lb["day"], days).ok:
            return _locked_infeasible(
                f"locked block {lb.get('locked_block_id')} has unknown day "
                f"'{lb['day']}'.")
        if not check_block_geometry(lb["start_period"], lb["length"],
                                    num_periods).ok:
            return _locked_infeasible(
                f"locked block {lb.get('locked_block_id')} does not fit in "
                f"a {num_periods}-period day.")
        if not check_break_geometry(lb["start_period"], lb["length"],
                                    break_after).ok:
            return _locked_infeasible(
                f"locked block {lb.get('locked_block_id')} spans the break.")
    # ---- Locked-vs-locked self-conflict (two fixed blocks collide) ----
    _lr, _lf, _lg, _lp, _lt = _locked_occupancy(locked_placements)
    def _dup(cells):
        seen, dups = set(), set()
        for c in cells:
            if c in seen:
                dups.add(c)
            seen.add(c)
        return dups
    _all_room = [(lb["room_id"], lb["day"], p)
                 for lb in locked_placements if lb.get("room_id") is not None
                 for p in range(lb["start_period"], lb["start_period"] + lb["length"])]
    _all_fac = [(lb["faculty_id"], lb["day"], p)
                for lb in locked_placements if lb.get("faculty_id") is not None
                for p in range(lb["start_period"], lb["start_period"] + lb["length"])]
    _all_grp = [(lb["group_key"], lb["day"], p)
                for lb in locked_placements if lb.get("group_key")
                for p in range(lb["start_period"], lb["start_period"] + lb["length"])]
    if _dup(_all_room) or _dup(_all_fac) or _dup(_all_grp):
        return _locked_infeasible(
            "two locked blocks book the same room, faculty, or student "
            "group at the same time.")
    # Hierarchy among locked blocks: locked lab vs locked section theory.
    _locked_sec_theory = {(lb["group_key"], lb["day"], p)
                          for lb in locked_placements
                          if lb.get("session_type") == "theory"
                          and lb.get("group_key", "").startswith("section:")
                          for p in range(lb["start_period"],
                                         lb["start_period"] + lb["length"])}
    for lb in locked_placements:
        if lb.get("parent_section_key"):
            for p in range(lb["start_period"], lb["start_period"] + lb["length"]):
                if (lb["parent_section_key"], lb["day"], p) in _locked_sec_theory:
                    return _locked_infeasible(
                        "a locked lab practical overlaps a locked "
                        "whole-section theory class for its own section.")
    # Locked faculty availability + HN1/H12 self-violation.
    for lb in locked_placements:
        unavail = faculty_unavailable.get(lb.get("faculty_id"), set())
        if not is_faculty_available(unavail, lb["day"], lb["start_period"],
                                    lb["length"]):
            return _locked_infeasible(
                f"locked block {lb.get('locked_block_id')} falls in an "
                f"unavailable slot for its faculty.")
    _theory_by_sec_day = {}
    for (gkey, day, p) in _lt:
        _theory_by_sec_day.setdefault((gkey, day), set()).add(p)
    for (gkey, day), occ in _theory_by_sec_day.items():
        bad = check_max_two_theory(occ, num_periods, break_after, gkey, day)
        if bad:
            return _locked_infeasible(
                "locked theory blocks alone violate MAX_TWO_THEORY "
                f"({gkey} on {day}).")
    if max_consecutive and max_consecutive > 0:
        _fac_by_day = {}
        for (fid, day, p) in _lf:
            _fac_by_day.setdefault((fid, day), set()).add(p)
        for (fid, day), occ in _fac_by_day.items():
            if not check_faculty_consecutive(occ, max_consecutive,
                                             faculty_id=fid, day=day,
                                             break_after=break_after).ok:
                return _locked_infeasible(
                    f"locked blocks alone exceed the consecutive-teaching "
                    f"limit for faculty {fid} on {day}.")

    # ---- Demand subtraction: locked periods are already placed ----
    locked_periods = {}
    for lb in locked_placements:
        aid = lb.get("assignment_id")
        if aid is not None:
            locked_periods[aid] = locked_periods.get(aid, 0) + (lb["length"] or 0)
    for aid, total in locked_periods.items():
        match = next((a for a in assignments if getattr(a, "id", None) == aid), None)
        if match is None:
            return _locked_infeasible(
                f"locked block references missing assignment {aid}.")
        if total > (getattr(match, "periods_per_week", 0) or 0):
            return _locked_infeasible(
                f"locked periods ({total}) exceed assignment {aid} "
                f"periods/week ({match.periods_per_week}).")
    residual = assignments
    if locked_periods:
        residual, _ = _residual_assignments(assignments, locked_periods)
        if residual is None:
            return _locked_infeasible("locked periods exceed demand.")
        if not residual:
            return "OPTIMAL", [], None

    # ---- Phase 6F: split normal vs specialization assignments ----
    specialization_data = dict(specialization_data or {})
    normal_assignments = [a for a in residual if not _is_spec_assignment(a)]
    spec_assignments = [a for a in residual if _is_spec_assignment(a)]
    sessions = expand_sessions(normal_assignments)
    spec_sessions, spec_by_spec = _expand_spec_sessions(
        spec_assignments, specialization_data)
    # Active cohorts: enrollment -> [spec_ids with sessions].
    spec_cohorts = {}
    spec_section_union = {}  # section_id -> enrollment_id (one cohort per section)
    if spec_sessions:
        for sid, idxs in spec_by_spec.items():
            if not idxs:
                continue
            info = specialization_data.get(sid, {})
            enr = info.get("enrollment_id")
            spec_cohorts.setdefault(enr, []).append(sid)
            for sec in info.get("section_ids", []) or []:
                # Enrollment invariant is enforced at membership time; the
                # scheduler trusts it and maps each section to its cohort.
                spec_section_union.setdefault(sec, enr)
        # Sync feasibility: same session count + same (length, type) per index.
        for enr, sids in sorted(spec_cohorts.items(), key=lambda kv: str(kv[0])):
            sigs = {}
            for sid in sids:
                seq = [(spec_sessions[i]["length"],
                        spec_sessions[i]["session_type"])
                       for i in spec_by_spec.get(sid, [])]
                sigs[sid] = seq
            ref_sid = sorted(sids, key=str)[0]
            ref = sigs[ref_sid]
            for sid in sorted(sids, key=str)[1:]:
                if sigs[sid] != ref:
                    return ("INFEASIBLE", [],
                            f"SPECIALIZATION_SYNC: specialization {sid} demand "
                            f"{sigs[sid]} does not match cohort pattern {ref} "
                            f"in enrollment {enr}: all specializations must share "
                            f"identical session counts, block lengths, and session "
                            f"types.")
        # Per-cohort ordered session-index matrix for equality constraints:
        # cohort_order[enr] = {index_i: {spec_id: global_s_idx}}.
        # NOTE: spec_by_spec holds LOCAL indexes into spec_sessions; they
        # are converted to GLOBAL indexes after the combined list is built.
    cohort_order = {}
    num_normal = len(sessions)
    if spec_sessions and spec_cohorts:
        for enr, sids in spec_cohorts.items():
            sids_sorted = sorted(sids, key=str)
            n = len(spec_by_spec.get(sids_sorted[0], []))
            order = {}
            for i in range(n):
                per_spec = {}
                for sid in sids_sorted:
                    per_spec[sid] = num_normal + spec_by_spec[sid][i]
                order[i] = per_spec
            cohort_order[enr] = order
        # Convert per-spec lists to global indexes for later use.
        for sid in list(spec_by_spec.keys()):
            spec_by_spec[sid] = [num_normal + li for li in spec_by_spec[sid]]
    # Combined session list preserves 6E behavior when no specs exist.
    sessions = list(sessions) + list(spec_sessions)
    is_spec_idx = [False] * num_normal + [True] * len(spec_sessions)
    if not sessions:
        return "NO_SESSIONS", [], "No teaching assignments to schedule."

    locked_room, locked_fac, locked_group, locked_parent_fp, locked_theory = \
        _locked_occupancy(locked_placements)
    # Per (group_key, day) locked-theory period sets for HN1 pruning.
    locked_theory_day = {}
    for (gkey, day, p) in locked_theory:
        locked_theory_day.setdefault((gkey, day), set()).add(p)
    locked_fac_day = {}
    for (fid, day, p) in locked_fac:
        locked_fac_day.setdefault((fid, day), set()).add(p)

    model = cp_model.CpModel()

    # x[(s_idx, day, start, room_id)] = BoolVar
    x = {}
    session_options = [[] for _ in sessions]  # list of (day,start,room_id) per session

    def _conflicts_locked(sess, day, start, room_id):
        length = sess["length"]
        # Phase 6F: specialization sessions occupy every participating
        # section (conservative section-level model).
        spec_sections = sess.get("section_ids") or []
        for p in range(start, start + length):
            if (room_id, day, p) in locked_room:
                return True
            if (sess["faculty_id"], day, p) in locked_fac:
                return True
            if spec_sections:
                for sec_id in spec_sections:
                    if (f"section:{sec_id}", day, p) in locked_group:
                        return True
                    if (f"__parent__:section:{sec_id}", day, p) in locked_parent_fp:
                        return True
                # Spec group keys never collide with locked normal groups;
                # room/faculty/section checks above are the footprint.
                continue
            if (sess["group_key"], day, p) in locked_group:
                return True
            parent = sess.get("parent_section_key")
            if parent and (parent, day, p) in _locked_sec_theory_cells():
                return True
            if sess["session_type"] == "theory" and sess["group_key"].startswith("section:"):
                if (f"__parent__:{sess['group_key']}", day, p) in locked_parent_fp:
                    return True
        return False

    def _locked_sec_theory_cells():
        return _locked_sec_theory

    def _spec_hn1_prune(sess, day, start):
        """Phase 6F: prune a spec theory candidate when candidate + locked
        theory alone already covers a 3-window for ANY participating
        section (unavoidable in any solution containing it)."""
        if sess.get("session_type") != "theory":
            return False
        for sec_id in sess.get("section_ids", []) or []:
            combo = (set(locked_theory_day.get((f"section:{sec_id}", day), set()))
                     | set(range(start, start + sess["length"])))
            if check_max_two_theory(combo, num_periods, break_after,
                                    sess.get("group_label", "?"), day):
                return True
        return False

    # Home room (v8 rule): a section's own theory classes are pinned to its
    # home room whenever that room fits them; it stays free for others
    # whenever the section isn't using it.
    from backend.solver.soft_objectives import normalize_preferred_rooms
    _home = normalize_preferred_rooms(preferred_theory_rooms, rooms) if preferred_theory_rooms else {}
    # A home room shared by two classes is still a pin for both: their
    # theory just never overlaps (the room can hold one class at a time).

    for s_idx, sess in enumerate(sessions):
        rooms_ok = compatible_rooms(sess, rooms)
        if _home and sess["session_type"] == "theory" and not is_spec_idx[s_idx] \
                and str(sess.get("group_key", "")).startswith("section:"):
            try:
                _hid = _home.get(int(sess["group_key"].split(":", 1)[1]))
            except ValueError:
                _hid = None
            _pinned = [r for r in rooms_ok if _hid is not None and r.id == _hid]
            if _pinned:
                rooms_ok = _pinned
        if not rooms_ok:
            if is_spec_idx[s_idx]:
                return ("INFEASIBLE", [],
                        f"SPECIALIZATION_CAPACITY: no compatible room exists "
                        f"for specialization '{sess.get('spec_name', '?')}' "
                        f"({sess['session_type']}, {sess['group_size']} students). "
                        f"Add a {'lab' if sess['session_type']=='practical' else 'theory'} "
                        f"room with enough capacity.")
            if allow_unplaced:
                continue
            return "INFEASIBLE", [], (
                f"No compatible room exists for '{sess['group_label']}' "
                f"({sess['session_type']}, {sess['group_size']} students). "
                f"Add a {'lab' if sess['session_type']=='practical' else 'theory'} "
                f"room with enough capacity."
            )
        starts = valid_starts(sess["length"], num_periods, break_after)
        if not starts and allow_unplaced and not is_spec_idx[s_idx]:
            continue
        if not starts:
            return "INFEASIBLE", [], (
                f"Session length {sess['length']} for '{sess['group_label']}' "
                f"doesn't fit in any day (num_periods={num_periods})."
            )
        unavail = faculty_unavailable.get(sess["faculty_id"], set())
        for day in days:
            for start in starts:
                # Phase 6C: H9 faculty-availability pruning via shared rule.
                if not is_faculty_available(unavail, day, start, sess["length"]):
                    continue
                # Phase 6E: HN1 pruning — candidate + locked theory alone
                # covering a full 3-window is unavoidable in any solution
                # containing this candidate (more sessions only extend the
                # streak), so drop it. Wider violations stay as CP-SAT
                # constraints below.
                if (locked_placements and sess["session_type"] == "theory"
                        and sess["group_key"].startswith("section:")):
                    combo = (set(locked_theory_day.get((sess["group_key"], day), set()))
                             | set(range(start, start + sess["length"])))
                    if check_max_two_theory(combo, num_periods, break_after,
                                            sess["group_label"], day):
                        continue
                # Phase 6F: same pruning for specialization theory, once
                # per participating section (never multiply-counted).
                if (locked_placements and is_spec_idx[s_idx]
                        and sess["session_type"] == "theory"):
                    if _spec_hn1_prune(sess, day, start):
                        continue
                # Phase 6E: H12 pruning — candidate + locked faculty run
                # already exceeding the limit can never be repaired.
                if max_consecutive and max_consecutive > 0 and locked_placements:
                    fbase = set(locked_fac_day.get((sess["faculty_id"], day), set()))
                    fbase.update(range(start, start + sess["length"]))
                    if max_run_length(fbase, break_after) > max_consecutive:
                        continue
                for room in rooms_ok:
                    if locked_placements:
                        clash = False
                        for p in range(start, start + sess["length"]):
                            if (room.id, day, p) in locked_room:
                                clash = True
                                break
                        if clash:
                            continue
                        if _conflicts_locked(sess, day, start, room.id):
                            continue
                    var = model.NewBoolVar(f"x_{s_idx}_{day}_{start}_{room.id}")
                    x[(s_idx, day, start, room.id)] = var
                    session_options[s_idx].append((day, start, room.id))

    if objective_mode == "greedy":
        # Low-memory fallback: the greedy builder alone (no CP-SAT model is
        # built). Only used when it can honour every hard rule by itself:
        # no specialization cohorts, no locked blocks, lunch not a hard rule.
        if any(is_spec_idx) or locked_placements or (lunch_window and not lunch_soft):
            return "UNKNOWN", [], "greedy fallback not applicable"
        from backend.solver.greedy import build_greedy_hint, score_timetable
        budget = float(os.environ.get("SOLVER_GREEDY_SECONDS", "20"))
        t_end = time.monotonic() + budget
        hint, best = None, None
        seed = 7
        # Several randomised greedy builds; keep the most compact complete one
        # (fewest gaps, a free lunch period, light days).
        while True:
            cand = build_greedy_hint(
                sessions, session_options, days, num_periods, break_after,
                max_consecutive, room_capacity=room_capacity, seed=seed,
                time_budget=max(1.0, min(4.0, t_end - time.monotonic())),
                avoid_periods=lunch_window)
            if len(cand) == len(sessions):
                sc = score_timetable(sessions, cand, lunch_window)
                if best is None or sc < best:
                    hint, best = cand, sc
            seed += 1
            if time.monotonic() >= t_end or seed > 7 + 200:
                break
        if hint is None:
            return "UNKNOWN", [], "greedy could not place every class"
        placements = [{"assignment_id": sessions[i]["assignment_id"],
                       "day": hint[i][0], "start_period": hint[i][1],
                       "length": sessions[i]["length"], "room_id": hint[i][2]}
                      for i in range(len(sessions))]
        return "FEASIBLE", placements, None

    lunch_skips = []
    err = apply_hard_constraints(
        model, sessions, session_options, x, is_spec_idx,
        days, num_periods, break_after, max_consecutive,
        rooms, locked_placements, locked_room, locked_fac,
        locked_group, locked_theory, locked_ids,
        cohort_order, spec_section_union,
        _locked_infeasible, room_capacity=room_capacity,
        lunch_window=lunch_window, lunch_soft=lunch_soft, allow_unplaced=allow_unplaced,
        soft_out=lunch_skips,
    )
    if err is not None:
        return err

    if objective_mode == "full" and objective_style == "balanced":
        from backend.solver.soft_objectives import build_balanced_objective
        build_balanced_objective(
            model, sessions, session_options, x, rooms, days,
            num_periods, preferred_theory_rooms, faculty_preferences,
            unplaced_ok=([i for i in range(len(sessions)) if not is_spec_idx[i]]
                         if allow_unplaced else None),
            lunch_skips=lunch_skips)
    elif objective_mode == "full":
        build_objective(
            model, sessions, session_options, x, rooms, days,
            num_periods, preferred_theory_rooms, faculty_preferences,
            unplaced_ok=([i for i in range(len(sessions)) if not is_spec_idx[i]]
                         if allow_unplaced else None),
            room_capacity=room_capacity,
            pack_rooms=os.environ.get("SOLVER_PACK_ROOMS", "1") != "0",
            lunch_skips=lunch_skips,
        )
    elif objective_mode == "minextra":
        model.Minimize(sum(sessions[i]["length"] * x[(i, d, st, r)]
                           for i in range(len(sessions))
                           for (d, st, r) in session_options[i]
                           if d not in ("Mon", "Tue", "Wed", "Thu", "Fri")))
    elif objective_mode == "start":
        # v8 objective only: earliest starts (compact days). Cheap.
        model.Minimize(sum(st * x[(i, d, st, r)]
                           for i in range(len(sessions))
                           for (d, st, r) in session_options[i]))
    elif objective_mode == "place" and allow_unplaced:
        model.Maximize(sum(sessions[i]["length"] * x[(i, d, st, r)]
                           for i in range(len(sessions))
                           for (d, st, r) in session_options[i]))
    elif lunch_skips:
        # Feasibility phase with 'preferred' lunch: still skip as few
        # lunches as possible.
        model.Minimize(sum(lunch_skips))
    # objective_mode == "none": pure feasibility (fastest)

    if hint_choice:
        for s_idx, opts in enumerate(session_options):
            choice = hint_choice.get(s_idx)
            if choice is None:
                continue
            for o in opts:
                model.AddHint(x[(s_idx,) + tuple(o)], 1 if tuple(o) == tuple(choice) else 0)

    # Warm start: a fast greedy timetable as a solution hint, so CP-SAT
    # begins from a feasible point instead of searching for one (on big
    # instances that first search took 20s+ even on 2 dedicated cores).
    hint_complete = False
    # Greedy warm start (on by default): places every class in well under a
    # second, so even a single slow CPU starts CP-SAT from a complete
    # timetable and only has to verify/repair and polish it.
    if os.environ.get("SOLVER_GREEDY_HINT", "1") == "1" and not hint_choice:
        try:
            from backend.solver.greedy import build_greedy_hint
            _t0 = time.monotonic()
            hint = build_greedy_hint(
                sessions, session_options, days, num_periods, break_after,
                max_consecutive,
                skip={i for i, flag in enumerate(is_spec_idx) if flag},
                room_capacity=room_capacity)
            for s_idx, opts in enumerate(session_options):
                choice = hint.get(s_idx)
                if choice is None:
                    continue
                for o in opts:
                    is_choice = tuple(o) == tuple(choice)
                    model.AddHint(x[(s_idx,) + tuple(o)], 1 if is_choice else 0)
                    if objective_mode == "place" and allow_unplaced and not is_choice:
                        # Best-effort fallback: keep each greedy placement or
                        # drop it; only greedy-unplaced classes may move. A
                        # small model that always yields a timetable fast.
                        model.Add(x[(s_idx,) + tuple(o)] == 0)
            hint_complete = len(hint) == len(sessions)
            if os.environ.get("SOLVER_DEBUG"):
                print(f"[solver] greedy placed {len(hint)}/{len(sessions)} in "
                      f"{time.monotonic() - _t0:.2f}s", flush=True)
        except Exception as exc:  # the hint is an optimisation only
            if os.environ.get("SOLVER_DEBUG"):
                print(f"[solver] greedy hint failed: {exc!r}", flush=True)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_seconds
    if os.environ.get("SOLVER_LOG") == "1":
        solver.parameters.log_search_progress = True
    # (repair_hint is applied below, single-worker only)
    # Each CP-SAT worker costs ~250 MB on a campus-sized model; one worker
    # plus the greedy warm start fits a 512 MB server and still finishes in
    # seconds. Raise SOLVER_MAX_WORKERS on bigger machines for more polish.
    try:
        max_workers = int(os.environ.get("SOLVER_MAX_WORKERS") or _default_workers())
    except ValueError:
        max_workers = _default_workers()
    solver.parameters.num_search_workers = max(1, max_workers)
    try:
        cap = int(os.environ.get("SOLVER_MAX_MEMORY_MB") or 0)
    except ValueError:
        cap = 0
    if cap > 0:
        # CP-SAT stops the search (keeping its best timetable) instead of
        # growing past this, so a small server is never pushed out of memory.
        solver.parameters.max_memory_in_mb = cap
    # repair_hint makes one worker start from the hinted timetable. OR-Tools
    # aborts the whole process ("fixed_search != nullptr") if it is combined
    # with several workers, so only use it single-threaded.
    if (hint_complete or hint_choice) and solver.parameters.num_search_workers == 1:
        solver.parameters.repair_hint = True
    # Stop as soon as the solution is provably within the gap of optimal
    # instead of burning the whole time limit proving optimality. The
    # objective is time-compactness, so a ~1% gap is invisible to users.
    try:
        gap = float(os.environ.get("SOLVER_RELATIVE_GAP", "0.01"))
    except ValueError:
        gap = 0.01
    if gap > 0:
        solver.parameters.relative_gap_limit = gap
    status = _solve_with_stall_stop(solver, model, stall_seconds)

    if status == cp_model.INFEASIBLE:
        msg = ("No valid timetable could be found with the current data and "
               "constraints. Try adding more rooms, relaxing faculty availability, "
               "or checking for faculty overloaded across too many sections.")
        if locked_ids:
            msg += (f" Locked block(s) {sorted(locked_ids)} are part of the "
                    f"conflict and were not moved.")
        return "INFEASIBLE", [], msg
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        # Phase 6T: the solver did NOT prove infeasibility — it stopped
        # without a solution (timeout/UNKNOWN) or rejected the model
        # (MODEL_INVALID). These must never be reported as INFEASIBLE.
        if status == cp_model.MODEL_INVALID:
            return ("MODEL_INVALID", [],
                    "The scheduling model was rejected by the solver. "
                    "Please try again; if the problem persists, contact support.")
        msg = ("The scheduler could not finish within the time limit, so no "
               "timetable was produced and feasibility is unknown. Try again "
               "(a longer run may succeed), reduce demand, or add "
               "rooms/faculty availability.")
        if locked_ids:
            msg += (f" Locked block(s) {sorted(locked_ids)} were not moved.")
        return "UNKNOWN", [], msg

    placements = []
    for s_idx, sess in enumerate(sessions):
        for (d, start, r) in session_options[s_idx]:
            if solver.Value(x[(s_idx, d, start, r)]) == 1:
                if choice_out is not None:
                    choice_out[s_idx] = (d, start, r)
                placements.append({
                    "assignment_id": sess["assignment_id"],
                    "day": d,
                    "start_period": start,
                    "length": sess["length"],
                    "room_id": r,
                })
                break

    status_str = "OPTIMAL" if status == cp_model.OPTIMAL else "FEASIBLE"
    if allow_unplaced:
        placed_by_assignment = {}
        for pl in placements:
            placed_by_assignment[pl["assignment_id"]] = (
                placed_by_assignment.get(pl["assignment_id"], 0) + pl["length"])
        demand = {}
        for i, sess in enumerate(sessions):
            if is_spec_idx[i]:
                continue
            demand[sess["assignment_id"]] = demand.get(sess["assignment_id"], 0) + sess["length"]
        unplaced = [{"assignment_id": aid, "missing_periods": need - placed_by_assignment.get(aid, 0),
                     "required_periods": need}
                    for aid, need in demand.items()
                    if need - placed_by_assignment.get(aid, 0) > 0]
        if unplaced:
            return "PARTIAL", placements, {"unplaced": unplaced,
                                           "proven_best": status == cp_model.OPTIMAL}
    return status_str, placements, None


class _ImprovementTracker(cp_model.CpSolverSolutionCallback):
    """Records when the solver last found a better solution."""

    def __init__(self):
        super().__init__()
        self.last_improvement = None

    def on_solution_callback(self):
        self.last_improvement = time.monotonic()
        if os.environ.get('SOLVER_DEBUG'):
            print(f'[solver] obj={self.ObjectiveValue()} bound={self.BestObjectiveBound()} t={self.WallTime():.1f}', flush=True)


def _solve_with_stall_stop(solver, model, stall_override=None):
    """Solve, but stop early once the incumbent has stalled.

    The compactness objective is hard to *prove* optimal, so without this
    every run burned the full time limit even though the best timetable was
    found in the first few seconds. ``SOLVER_STALL_SECONDS`` (default 6)
    controls how long to wait without improvement; 0 disables it.
    """
    try:
        stall = float(os.environ.get("SOLVER_STALL_SECONDS", "6"))
    except ValueError:
        stall = 6.0
    if stall_override is not None:
        stall = stall_override
    if stall <= 0:
        return solver.Solve(model)
    tracker = _ImprovementTracker()
    done = threading.Event()

    def watchdog():
        while not done.wait(0.25):
            last = tracker.last_improvement
            if last is not None and time.monotonic() - last >= stall:
                solver.StopSearch()
                return

    t = threading.Thread(target=watchdog, daemon=True)
    t.start()
    try:
        return solver.Solve(model, tracker)
    finally:
        done.set()
        t.join(timeout=1)
