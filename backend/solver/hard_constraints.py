"""CP-SAT hard constraints (occupancy, hierarchy, specialization sync, consecutive, HN1)."""
import itertools

from backend.schedule_rules import (
    hn1_windows,
    overlap_count,
)


def apply_hard_constraints(model, sessions, session_options, x, is_spec_idx,
                           days, num_periods, break_after, max_consecutive,
                           rooms, locked_placements, locked_room, locked_fac,
                           locked_grp, locked_theory, locked_ids,
                           cohort_order, spec_section_union,
                           _locked_infeasible, room_capacity=None,
                           lunch_window=None, allow_unplaced=False,
                           lunch_soft=False, soft_out=None):
    for s_idx, sess in enumerate(sessions):
        opts = session_options[s_idx]
        if not opts and allow_unplaced and not is_spec_idx[s_idx]:
            continue  # best-effort: reported as unplaced
        if not opts:
            if is_spec_idx[s_idx]:
                msg = (f"SPECIALIZATION_OVERLAP: specialization "
                       f"'{sess.get('spec_name', '?')}' "
                       f"(assignment {sess['assignment_id']}) has no legal "
                       f"day/period/room slot — check faculty availability, "
                       f"rooms, locked blocks, and participating-section "
                       f"occupancy.")
            else:
                msg = (f"'{sess['group_label']}' ({sess['subject_id']}) has no legal "
                       f"day/period/room slot at all — check faculty availability and room setup.")
            if locked_ids:
                msg += (f" Locked block(s) {sorted(locked_ids)} leave no feasible "
                        f"placement for assignment {sess['assignment_id']}.")
            return "INFEASIBLE", [], msg
        # H1 (schedule_rules.check_session_coverage is the logical counterpart):
        # every session is placed exactly once.
        if allow_unplaced and not is_spec_idx[s_idx]:
            # Best-effort: placed at most once; leaving it out is heavily
            # penalised in the objective (see build_objective).
            model.Add(sum(x[(s_idx, d, st, r)] for (d, st, r) in opts) <= 1)
        else:
            model.Add(sum(x[(s_idx, d, st, r)] for (d, st, r) in opts) == 1)

    # ---- Resource occupancy expressions per (resource, day, period) ----
    def build_occupancy(key_func):
        occ = {}
        for s_idx, sess in enumerate(sessions):
            key = key_func(sess)
            for (d, start, r) in session_options[s_idx]:
                var = x[(s_idx, d, start, r)]
                for p in range(start, start + sess["length"]):
                    occ.setdefault((key, d, p), []).append(var)
        return occ

    room_occ = {}
    for s_idx, sess in enumerate(sessions):
        for (d, start, r) in session_options[s_idx]:
            var = x[(s_idx, d, start, r)]
            for p in range(start, start + sess["length"]):
                room_occ.setdefault((r, d, p), []).append(var)
    # H5 (logical counterpart: schedule_rules.check_no_overlap over room occupancy).
    # room_capacity: pooled identical rooms (runner.run_scheduler) — a pool
    # of k rooms may host up to k simultaneous blocks.
    for key, vlist in room_occ.items():
        cap = (room_capacity or {}).get(key[0], 1)
        if len(vlist) > cap:
            model.Add(sum(vlist) <= cap)

    fac_occ = build_occupancy(lambda sess: sess["faculty_id"])
    # H6 (logical counterpart: schedule_rules.check_no_overlap over faculty occupancy).
    for key, vlist in fac_occ.items():
        model.Add(sum(vlist) <= 1)

    group_occ = build_occupancy(lambda sess: sess["group_key"])
    # H7 (logical counterpart: schedule_rules.check_no_overlap over group occupancy).
    for key, vlist in group_occ.items():
        model.Add(sum(vlist) <= 1)

    # ---- Section <-> its lab groups must never overlap ----
    # H8 (logical counterpart: schedule_rules.find_hierarchy_overlaps).
    # (a lab group's session and a whole-section theory session would
    # otherwise be allowed to run at the same time, which is impossible
    # since the lab group's students are also section students)
    parent_of = {}
    for sess in sessions:
        if sess.get("parent_section_key"):
            parent_of[sess["group_key"]] = sess["parent_section_key"]
    for child_key, parent_key in parent_of.items():
        dp_keys = {k[1:] for k in group_occ if k[0] == child_key} | {k[1:] for k in group_occ if k[0] == parent_key}
        for (d, p) in dp_keys:
            child_vars = group_occ.get((child_key, d, p), [])
            parent_vars = group_occ.get((parent_key, d, p), [])
            if child_vars and parent_vars:
                model.Add(sum(child_vars) + sum(parent_vars) <= 1)

    # ---- Electives vs the regular classes of the same program+year ----
    # Elective students also sit in the year's regular classes, so no
    # elective (or its lab groups) may overlap any regular class (or its lab
    # groups) of that year. Electives may run in parallel with each other.
    elective_cohorts = {sess["cohort"] for sess in sessions
                        if sess.get("elective") and sess.get("cohort") is not None}
    if elective_cohorts:
        side_occ = {}
        for s_idx, sess in enumerate(sessions):
            coh = sess.get("cohort")
            if coh not in elective_cohorts:
                continue
            side = "E" if sess.get("elective") else "C"
            for (d, start, r) in session_options[s_idx]:
                var = x[(s_idx, d, start, r)]
                for p in range(start, start + sess["length"]):
                    side_occ.setdefault((coh, d, p, side), []).append(var)
        for (coh, d, p, side), evars in side_occ.items():
            if side != "E":
                continue
            cvars = side_occ.get((coh, d, p, "C"))
            if not cvars:
                continue
            busy = model.NewBoolVar(f"elective_busy_{coh}_{d}_{p}")
            for v in evars:
                model.AddImplication(v, busy)
            for v in cvars:
                model.Add(v + busy <= 1)

    # ---- Phase 6F: specialization synchronization + section occupancy ----
    # Explicit equality (never hope independent choices coincide):
    # start(Cyber,i) = start(AI,i) = start(FullStack,i) and day equal,
    # lengths already validated equal. Rooms/faculty may differ.
    if cohort_order:
        for enr, order in cohort_order.items():
            for i, per_spec in order.items():
                lengths = {sessions[gidx]["length"] for gidx in per_spec.values()}
                if len(lengths) != 1:
                    return ("INFEASIBLE", [],
                            f"SPECIALIZATION_SYNC: block lengths differ within "
                            f"cohort {enr} session {i}: {sorted(lengths)}.")
                all_ds = set()
                for gidx in per_spec.values():
                    for (d, st, _r) in session_options[gidx]:
                        all_ds.add((d, st))
                first_sid = sorted(per_spec, key=str)[0]
                first_gidx = per_spec[first_sid]
                for (d, st) in sorted(all_ds):
                    first_vars = [x[(first_gidx, d, st, r)]
                                  for (dd, ss, r) in session_options[first_gidx]
                                  if dd == d and ss == st
                                  and (first_gidx, d, st, r) in x]
                    for sid in sorted(per_spec, key=str)[1:]:
                        gidx = per_spec[sid]
                        other_vars = [x[(gidx, d, st, r)]
                                      for (dd, ss, r) in session_options[gidx]
                                      if dd == d and ss == st
                                      and (gidx, d, st, r) in x]
                        if not first_vars and not other_vars:
                            continue
                        model.Add(sum(first_vars) == sum(other_vars))
        # Cohort internal non-overlap + conservative section blocking.
        # A synchronized slot blocks every participating section once
        # (never triple-counted): representative indicator per (cohort,i).
        for enr, order in cohort_order.items():
            sids_sorted = sorted(order[0].keys(), key=str) if order else []
            if not sids_sorted:
                continue
            rep_by_i = {i: per_spec[sids_sorted[0]]
                        for i, per_spec in order.items()}
            sections_in_cohort = sorted(
                sec for sec, e in spec_section_union.items() if e == enr)
            # Internal: at most one synchronized session covers a cell.
            for d in days:
                for p in range(num_periods):
                    covering = []
                    for i, rep_idx in rep_by_i.items():
                        rep_len = sessions[rep_idx]["length"]
                        for (od, st, r) in session_options[rep_idx]:
                            if od != d:
                                continue
                            if st <= p < st + rep_len:
                                covering.append(x[(rep_idx, od, st, r)])
                    if len(covering) > 1:
                        model.Add(sum(covering) <= 1)
            # Section blocking: normal section + cohort <= 1; each lab-group
            # of a participating section + cohort <= 1 (parallel labs of the
            # same section stay allowed when no specialization runs).
            lab_parent = {}  # lab group_key -> parent section id (int)
            for child_key, parent_key in parent_of.items():
                if parent_key.startswith("section:"):
                    try:
                        pid = int(parent_key.split(":", 1)[1])
                    except (ValueError, IndexError):
                        continue
                    lab_parent[child_key] = pid
            for sec_id in sections_in_cohort:
                sec_key = f"section:{sec_id}"
                for d in days:
                    for p in range(num_periods):
                        cohort_vars = []
                        for i, rep_idx in rep_by_i.items():
                            rep_len = sessions[rep_idx]["length"]
                            for (od, st, r) in session_options[rep_idx]:
                                if od != d:
                                    continue
                                if st <= p < st + rep_len:
                                    cohort_vars.append(x[(rep_idx, od, st, r)])
                        if not cohort_vars:
                            continue
                        sec_vars = group_occ.get((sec_key, d, p), [])
                        if sec_vars:
                            model.Add(sum(sec_vars) + sum(cohort_vars) <= 1)
                        elif len(cohort_vars) > 1:
                            # No normal class here, but keep internal guard
                            # (already added above; skip duplicate).
                            pass
                        for lab_key, pid in lab_parent.items():
                            if pid != sec_id:
                                continue
                            lab_vars = group_occ.get((lab_key, d, p), [])
                            if lab_vars:
                                model.Add(sum(lab_vars) + sum(cohort_vars) <= 1)

    # ---- Labs: a group takes at most one lab of the same subject per day
    # (labs_per_week > 1 spreads over different days).
    lab_by_assignment = {}
    for s_idx, sess in enumerate(sessions):
        if sess["session_type"] == "practical" and not is_spec_idx[s_idx]:
            lab_by_assignment.setdefault(sess["assignment_id"], []).append(s_idx)
    for idxs in lab_by_assignment.values():
        if len(idxs) < 2:
            continue
        for d in days:
            day_vars = [x[(i, dd, st, r)] for i in idxs
                        for (dd, st, r) in session_options[i] if dd == d]
            if len(day_vars) > 1:
                model.Add(sum(day_vars) <= 1)

    # ---- Flexible lunch: one free lunch-window period per teacher and
    # per section, every day. The period is chosen by the solver, so each
    # group's lunch lands wherever it fits best ("whenever they're free").
    window = sorted({p for p in (lunch_window or []) if 0 <= p < num_periods})
    if window:
        need_free = len(window) - 1
        # Teachers: faculty occupancy is already <= 1 per period (H6).
        for fid in {sess["faculty_id"] for sess in sessions}:
            for d in days:
                terms = []
                const = 0
                for p in window:
                    terms.extend(fac_occ.get((fid, d, p), []))
                    if (fid, d, p) in locked_fac:
                        const += 1
                if const > need_free and not lunch_soft:
                    return _locked_infeasible(
                        f"locked blocks leave faculty {fid} no lunch period on {d}.")
                if terms and len(terms) + const > need_free:
                    if lunch_soft:
                        skip = model.NewBoolVar(f"nolunch_f{fid}_{d}")
                        soft_out.append(skip)
                        model.Add(sum(terms) + const <= need_free + skip)
                    else:
                        model.Add(sum(terms) + const <= need_free)
        # Sections: busy if the section, any of its lab groups, or a
        # specialization it takes is in class (lab groups may run in
        # parallel, so use one busy indicator per period).
        children = {}
        for child_key, parent_key in parent_of.items():
            children.setdefault(parent_key, []).append(child_key)
        spec_vars_by_sec = {}
        for s_idx, sess in enumerate(sessions):
            for sec_id in (sess.get("section_ids") or []):
                for (d, st, r) in session_options[s_idx]:
                    for p in range(st, st + sess["length"]):
                        if p in window:
                            spec_vars_by_sec.setdefault(
                                (f"section:{sec_id}", d, p), []).append(x[(s_idx, d, st, r)])
        section_keys = {sess["group_key"] for sess in sessions
                        if sess["group_key"].startswith("section:")}
        section_keys |= {sess["parent_section_key"] for sess in sessions
                         if sess.get("parent_section_key")}
        section_keys |= {k[0] for k in spec_vars_by_sec}
        for sec_key in section_keys:
            for d in days:
                busy_terms = []
                const = 0
                for p in window:
                    vars_p = list(group_occ.get((sec_key, d, p), []))
                    for ck in children.get(sec_key, []):
                        vars_p.extend(group_occ.get((ck, d, p), []))
                    vars_p.extend(spec_vars_by_sec.get((sec_key, d, p), []))
                    locked_here = ((sec_key, d, p) in locked_grp
                                   or any((ck, d, p) in locked_grp
                                          for ck in children.get(sec_key, [])))
                    if locked_here:
                        const += 1
                        continue
                    if not vars_p:
                        continue
                    if len(vars_p) == 1:
                        busy_terms.append(vars_p[0])
                    else:
                        b = model.NewBoolVar(f"busy_{sec_key}_{d}_{p}")
                        for v in vars_p:
                            model.AddImplication(v, b)
                        busy_terms.append(b)
                if const > need_free and not lunch_soft:
                    return _locked_infeasible(
                        f"locked blocks leave {sec_key} no lunch period on {d}.")
                if busy_terms and len(busy_terms) + const > need_free:
                    if lunch_soft:
                        skip = model.NewBoolVar(f"nolunch_{sec_key}_{d}")
                        soft_out.append(skip)
                        model.Add(sum(busy_terms) + const <= need_free + skip)
                    else:
                        model.Add(sum(busy_terms) + const <= need_free)

    # ---- Faculty consecutive-teaching / break constraint ----
    # H12 (logical counterpart: schedule_rules.check_faculty_consecutive; the
    # window-sum formulation over binary occupancy is equivalent to a
    # longest-run check).
    if max_consecutive and max_consecutive > 0:
        window = max_consecutive + 1
        fac_ids = {sess["faculty_id"] for sess in sessions}
        # Windows stay inside one teaching segment: the lunch break resets
        # the streak (teaching just before and just after lunch is not "in
        # a row"). Previously windows spanned the break, which wrongly
        # banned e.g. 11-1 + 2-3 and made lab-heavy loads infeasible.
        from backend.schedule_rules import teaching_segments
        _win_starts = [seg[i] for seg in teaching_segments(num_periods, break_after)
                       for i in range(len(seg) - window + 1)]
        for fid in fac_ids:
            for d in days:
                for p0 in _win_starts:
                    terms = []
                    for p in range(p0, p0 + window):
                        terms.extend(fac_occ.get((fid, d, p), []))
                    # Phase 6E: locked periods count as constants in the
                    # same window (pre-solve occupancy, never moved).
                    locked_n = sum(
                        1 for p in range(p0, p0 + window)
                        if (fid, d, p) in locked_fac) if locked_placements else 0
                    if terms:
                        if locked_n:
                            model.Add(sum(terms) + locked_n <= max_consecutive)
                        else:
                            model.Add(sum(terms) <= max_consecutive)
                    elif locked_n > max_consecutive:
                        return _locked_infeasible(
                            f"locked blocks exceed the consecutive-teaching "
                            f"limit for faculty {fid} on {d}.")

    # ---- HN1: max two consecutive theory periods per section per day ----
    # Logical counterpart: schedule_rules.check_max_two_theory. For every
    # section, day, and 3-period in-segment window: sum over theory-session
    # candidate booleans of (overlap-period count * boolean) <= 2.
    # Practical sessions contribute 0 and are excluded; each placement
    # boolean appears once per window with its period-weighted coefficient.
    # Phase 6F: specialization theory contributes ONCE per section per
    # period (representative indicator, never multiply-counted); practicals
    # contribute 0. Breaks/free periods reset via windows (same as normal).
    theory_by_section = {}
    for s_idx, sess in enumerate(sessions):
        if sess["session_type"] != "theory":
            continue
        if is_spec_idx[s_idx]:
            continue  # spec theory handled via representative below
        theory_by_section.setdefault(sess["group_key"], []).append(s_idx)
    # Representative spec-theory sessions per cohort/index (for HN1 terms).
    spec_theory_rep = {}  # (enrollment, section_id) -> [(rep_idx, length)]
    if cohort_order:
        for enr, order in cohort_order.items():
            sids_sorted = sorted(order[0].keys(), key=str) if order else []
            if not sids_sorted:
                continue
            sections_in_cohort = [sec for sec, e in spec_section_union.items()
                                  if e == enr]
            for i, per_spec in order.items():
                rep_idx = per_spec[sids_sorted[0]]
                if sessions[rep_idx]["session_type"] != "theory":
                    continue
                rep_len = sessions[rep_idx]["length"]
                for sec_id in sections_in_cohort:
                    spec_theory_rep.setdefault((enr, sec_id), []).append(
                        (rep_idx, rep_len))
    for sec_key in sorted(theory_by_section, key=str):
        for d in days:
            for window in hn1_windows(num_periods, break_after):
                terms = []
                for s_idx in theory_by_section[sec_key]:
                    length = sessions[s_idx]["length"]
                    for (od, start, r) in session_options[s_idx]:
                        if od != d:
                            continue
                        coeff = overlap_count(start, length, window)
                        if coeff:
                            terms.append(coeff * x[(s_idx, od, start, r)])
                # Phase 6F: add the cohort's spec-theory footprint once.
                if sec_key.startswith("section:"):
                    try:
                        _sid = int(sec_key.split(":", 1)[1])
                    except (ValueError, IndexError):
                        _sid = None
                    if _sid is not None:
                        _enr = spec_section_union.get(_sid)
                        if _enr is not None:
                            for (rep_idx, rep_len) in spec_theory_rep.get(
                                    (_enr, _sid), []):
                                for (od, start, r) in session_options[rep_idx]:
                                    if od != d:
                                        continue
                                    coeff = overlap_count(start, rep_len, window)
                                    if coeff:
                                        terms.append(
                                            coeff * x[(rep_idx, od, start, r)])
                # Phase 6E: locked theory periods in this window count as
                # constants (pre-solve occupancy, never moved).
                locked_n = sum(
                    1 for p in window
                    if (sec_key, d, p) in locked_theory) if locked_placements else 0
                if terms:
                    if locked_n:
                        model.Add(sum(terms) + locked_n <= 2)
                    else:
                        model.Add(sum(terms) <= 2)
                elif locked_n > 2:
                    return _locked_infeasible(
                        f"locked theory blocks violate MAX_TWO_THEORY "
                        f"({sec_key} on {d}, periods {list(window)}).")
    # Sections whose only theory is specialization theory (no normal theory
    # entry above) still need HN1 windows over spec + locked occupancy.
    if spec_theory_rep:
        covered_secs = {k for k in theory_by_section}
        for (enr, sec_id), reps in sorted(spec_theory_rep.items()):
            sec_key = f"section:{sec_id}"
            if sec_key in covered_secs:
                continue  # already constrained above (normal + spec)
            for d in days:
                for window in hn1_windows(num_periods, break_after):
                    terms = []
                    for (rep_idx, rep_len) in reps:
                        for (od, start, r) in session_options[rep_idx]:
                            if od != d:
                                continue
                            coeff = overlap_count(start, rep_len, window)
                            if coeff:
                                terms.append(coeff * x[(rep_idx, od, start, r)])
                    locked_n = sum(
                        1 for p in window
                        if (sec_key, d, p) in locked_theory) if locked_placements else 0
                    if terms:
                        if locked_n:
                            model.Add(sum(terms) + locked_n <= 2)
                        else:
                            model.Add(sum(terms) <= 2)
                    elif locked_n > 2:
                        return _locked_infeasible(
                            f"locked theory blocks violate MAX_TWO_THEORY "
                            f"({sec_key} on {d}, periods {list(window)}).")
    return None
