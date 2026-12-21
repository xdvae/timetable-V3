"""Greedy constructive timetable (+ local repair) used as a CP-SAT warm start.

CP-SAT on a large university (hundreds of sessions, tens of thousands of
placement booleans) can take tens of seconds just to find its *first*
feasible timetable — on a small cloud CPU that is minutes. A
most-constrained-first greedy with a small ejection-chain repair usually
builds a complete, valid timetable in about a second. We pass it to CP-SAT
as a solution hint: the solver starts from a feasible point and spends its
time *improving* it.

The greedy respects every hard rule the model enforces for normal sessions
(room / faculty / group no-overlap, section <-> lab-group hierarchy, break
geometry via the precomputed options, max consecutive teaching per segment,
at most two consecutive theory periods per section, electives vs regular
classes, and at most one lab of the same subject per group per day). It never decides
the outcome on its own: CP-SAT validates the hint against the real model, so
a wrong or partial hint can only slow the search down, never produce an
invalid timetable.
"""
import random
import time
from collections import defaultdict
from typing import Dict, List, Optional, Sequence, Set, Tuple

from backend.schedule_rules import teaching_segments


class _State:
    def __init__(self, sessions, session_options, num_periods, break_after,
                 max_consecutive, room_capacity=None):
        self.room_cap = room_capacity or {}
        self.sessions = sessions
        self.options = session_options
        self.segments = teaching_segments(num_periods, break_after)
        self.seg_of = {}
        for si, seg in enumerate(self.segments):
            for p in seg:
                self.seg_of[p] = si
        self.limit = max_consecutive if max_consecutive and max_consecutive > 0 else None
        self.room = defaultdict(set)      # (room/pool, day, period) -> {idx}
        self.fac = {}                     # (faculty, day, period) -> idx
        self.grp = {}                     # (group_key, day, period) -> idx
        self.fac_day = defaultdict(dict)  # (faculty, day) -> {period: idx}
        self.theory = defaultdict(dict)   # (section_key, day) -> {period: idx}
        self.day_load = defaultdict(int)  # (group_key, day) -> periods
        self.placed: Dict[int, Tuple] = {}
        # (assignment_id, day) -> {idx}: a group takes at most one lab of the
        # same subject per day (mirrors the model's hard lab rule).
        self.lab_day = defaultdict(set)
        # (cohort, "E"|"C", day, period) -> {idx}: electives vs regular classes
        self.side = defaultdict(set)
        self.elective_cohorts = {s.get("cohort") for s in sessions
                                 if s.get("elective") and s.get("cohort") is not None}
        children = defaultdict(set)
        for s in sessions:
            if s.get("parent_section_key"):
                children[s["parent_section_key"]].add(s["group_key"])
        self.blockers = []
        for s in sessions:
            keys = [s["group_key"]]
            if s.get("parent_section_key"):
                keys.append(s["parent_section_key"])
            elif s["group_key"].startswith("section:"):
                keys.extend(children.get(s["group_key"], ()))
            self.blockers.append(keys)

    # -- rule helpers
    def _run_violators(self, periods: Dict[int, int]) -> Set[int]:
        """Sessions inside any over-long same-segment run (empty if ok)."""
        if self.limit is None:
            return set()
        bad = set()
        run: List[int] = []
        prev = None
        for p in sorted(periods):
            if prev is not None and p == prev + 1 and self.seg_of.get(p) == self.seg_of.get(prev):
                run.append(p)
            else:
                run = [p]
            if len(run) > self.limit:
                bad.update(periods[q] for q in run)
            prev = p
        return bad

    def _hn1_violators(self, periods: Dict[int, int]) -> Set[int]:
        bad = set()
        for seg in self.segments:
            for i in range(len(seg) - 2):
                w = seg[i:i + 3]
                if all(p in periods for p in w):
                    bad.update(periods[p] for p in w)
        return bad

    def conflicts(self, i: int, opt: Tuple) -> Optional[Set[int]]:
        """Placed sessions that block placing i at opt (None if i itself
        would violate a rule no ejection can fix)."""
        d, st, r = opt
        s = self.sessions[i]
        span = range(st, st + s["length"])
        out: Set[int] = set()
        for p in span:
            occ = self.room.get((r, d, p))
            if occ and len(occ) >= self.room_cap.get(r, 1):
                out.update(occ)
            j = self.fac.get((s["faculty_id"], d, p))
            if j is not None:
                out.add(j)
            for k in self.blockers[i]:
                j = self.grp.get((k, d, p))
                if j is not None:
                    out.add(j)
            coh = s.get("cohort")
            if coh in self.elective_cohorts:
                other = "C" if s.get("elective") else "E"
                out.update(self.side.get((coh, other, d, p), ()))
        if s["session_type"] == "practical":
            out.update(self.lab_day.get((s["assignment_id"], d), set()) - {i})
        if self.limit is not None:
            per = dict(self.fac_day[(s["faculty_id"], d)])
            for p in span:
                per[p] = i
            v = self._run_violators(per)
            if v:
                out |= (v - {i})
                if v == {i}:
                    return None
        if s["session_type"] == "theory" and s["group_key"].startswith("section:"):
            per = dict(self.theory[(s["group_key"], d)])
            for p in span:
                per[p] = i
            v = self._hn1_violators(per)
            if v:
                out |= (v - {i})
                if v == {i}:
                    return None
        return out

    def place(self, i: int, opt: Tuple) -> None:
        d, st, r = opt
        s = self.sessions[i]
        for p in range(st, st + s["length"]):
            self.room[(r, d, p)].add(i)
            self.fac[(s["faculty_id"], d, p)] = i
            self.grp[(s["group_key"], d, p)] = i
            self.fac_day[(s["faculty_id"], d)][p] = i
            if s["session_type"] == "theory" and s["group_key"].startswith("section:"):
                self.theory[(s["group_key"], d)][p] = i
            if s.get("cohort") in self.elective_cohorts:
                self.side[(s["cohort"], "E" if s.get("elective") else "C", d, p)].add(i)
        if s["session_type"] == "practical":
            self.lab_day[(s["assignment_id"], d)].add(i)
        self.day_load[(s["group_key"], d)] += s["length"]
        self.placed[i] = opt

    def remove(self, i: int) -> Tuple:
        d, st, r = self.placed.pop(i)
        s = self.sessions[i]
        for p in range(st, st + s["length"]):
            self.room[(r, d, p)].discard(i)
            self.fac.pop((s["faculty_id"], d, p), None)
            self.grp.pop((s["group_key"], d, p), None)
            self.fac_day[(s["faculty_id"], d)].pop(p, None)
            self.theory[(s["group_key"], d)].pop(p, None)
            if s.get("cohort") in self.elective_cohorts:
                self.side[(s["cohort"], "E" if s.get("elective") else "C", d, p)].discard(i)
        if s["session_type"] == "practical":
            self.lab_day[(s["assignment_id"], d)].discard(i)
        self.day_load[(s["group_key"], d)] -= s["length"]
        return (d, st, r)

    def free_options(self, i: int, rng=None) -> List[Tuple]:
        gkey = self.sessions[i]["group_key"]
        ln = self.sessions[i]["length"]
        avoid = getattr(self, "avoid", ())
        opts = list(self.options[i])
        if rng is not None:
            rng.shuffle(opts)
        # Prefer slots that keep the lunch period free, then lighter days,
        # then earlier starts.
        opts.sort(key=lambda o: (any(p in avoid for p in range(o[1], o[1] + ln)),
                                 self.day_load[(gkey, o[0])], o[1]))
        return [o for o in opts if self.conflicts(i, o) == set()]


def build_greedy_hint(sessions: Sequence[Dict], session_options: Sequence[List[Tuple]],
                      days: Sequence[str], num_periods: int,
                      break_after: Optional[int], max_consecutive: Optional[int],
                      skip: Optional[set] = None,
                      time_budget: float = 4.0, seed: int = 7,
                      room_capacity: Optional[Dict] = None,
                      avoid_periods: Optional[Sequence[int]] = None) -> Dict[int, Tuple]:
    """Return {session_index: (day, start, room_id)} for the sessions placed."""
    skip = skip or set()
    deadline = time.monotonic() + time_budget
    rng = random.Random(seed)
    st = _State(sessions, session_options, num_periods, break_after, max_consecutive,
                room_capacity)
    st.avoid = set(avoid_periods or ())

    # Tightness: options per period, and how loaded the session's teacher is.
    fac_load = defaultdict(int)
    for s in sessions:
        fac_load[s["faculty_id"]] += s["length"]
    todo = [i for i in range(len(sessions)) if i not in skip and session_options[i]]
    vary = seed != 7  # seed 7 = the original deterministic build
    noise = {i: (rng.random() * 0.25 if vary else 0.0) for i in todo}
    todo.sort(key=lambda i: (len(session_options[i]) / max(1, sessions[i]["length"])
                             * (1 + noise[i]),
                             -fac_load[sessions[i]["faculty_id"]],
                             -sessions[i]["length"]))

    unplaced: List[int] = []
    for i in todo:
        free = st.free_options(i, rng if vary else None)
        if free:
            st.place(i, free[0])
        else:
            unplaced.append(i)

    # Repair: ejection chains. For a stuck session, try options blocked by a
    # single placed session; move that one elsewhere (recursively, bounded).
    def try_insert(i: int, depth: int, banned: Set[int]) -> bool:
        if time.monotonic() > deadline:
            return False
        free = st.free_options(i, rng)
        if free:
            st.place(i, free[0])
            return True
        if depth == 0:
            return False
        opts = list(session_options[i])
        rng.shuffle(opts)
        for o in opts[:60]:
            c = st.conflicts(i, o)
            if not c or len(c) > 1:
                continue
            (j,) = tuple(c)
            if j in banned:
                continue
            old = st.remove(j)
            if st.conflicts(i, o) == set():
                st.place(i, o)
                if try_insert(j, depth - 1, banned | {i}):
                    return True
                st.remove(i)
            st.place(j, old)
        return False

    rounds = 0
    while unplaced and time.monotonic() < deadline and rounds < 50:
        rounds += 1
        rng.shuffle(unplaced)
        still = []
        for i in unplaced:
            if not try_insert(i, 3, {i}):
                still.append(i)
        if len(still) == len(unplaced):
            # perturb: kick out a random blocker of each stuck session
            for i in still:
                opts = session_options[i]
                o = opts[rng.randrange(len(opts))]
                c = st.conflicts(i, o) or set()
                for j in list(c)[:2]:
                    st.remove(j)
                    still.append(j)
                if st.conflicts(i, o) == set():
                    st.place(i, o)
                    still.remove(i)
        unplaced = still
    return dict(st.placed)


def score_timetable(sessions, placed, lunch_window=None):
    """Lower is better: idle gaps inside each group's and teacher's day,
    days with no free lunch period, and uneven day loads."""
    lunch = set(lunch_window or [])
    occ = defaultdict(set)
    for i, (d, st, _r) in placed.items():
        s = sessions[i]
        for p in range(st, st + s["length"]):
            occ[("g", s["group_key"], d)].add(p)
            occ[("f", s["faculty_id"], d)].add(p)
            if s.get("parent_section_key"):
                occ[("g", s["parent_section_key"], d)].add(p)
    score = 0
    for (kind, _k, _d), ps in occ.items():
        gaps = (max(ps) - min(ps) + 1) - len(ps)
        score += gaps * (3 if kind == "g" else 2)
        if lunch and lunch <= ps:
            score += 10
        if len(ps) > 6:
            score += 2 * (len(ps) - 6)
    return score
