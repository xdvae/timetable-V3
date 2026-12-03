"""Fast, explainable feasibility pre-check run before the CP-SAT solve.

Every check here is a *necessary* condition: if one fails, no timetable can
exist, so we can say exactly why in milliseconds instead of letting the
solver burn its whole time limit and report "unknown". Checks never reject
data that could actually be scheduled (they are relaxations of the model's
hard constraints).

Checks
------
ROOM_SHORTAGE      teaching hours of a room type (for groups of a given size)
                   exceed what the compatible rooms can host in a week.
NO_COMPATIBLE_ROOM a group is bigger than every room of the needed type.
FACULTY_OVERLOAD   a teacher's hours (and multi-period lab blocks) cannot fit
                   in the week given availability, the lunch break and the
                   max-consecutive-teaching limit.
SECTION_OVERLOAD   a section's theory + lab time exceeds the week, or its
                   theory exceeds the "max two theory periods in a row" cap.
"""
from collections import defaultdict
from math import ceil
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from backend.schedule_rules import (
    check_room_compatible,
    hn1_weekly_capacity,
    teaching_segments,
)


def _fail(code: str, message: str, fix: str, **details) -> Dict:
    details = {k: v for k, v in details.items() if v is not None}
    details["fix"] = fix
    return {"code": code, "message": message, "details": details}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# --------------------------------------------------------------- room checks
def _blocks_per_room_week(length: int, num_days: int, segments) -> int:
    """How many blocks of `length` one room can host in a week."""
    return num_days * sum(len(seg) // length for seg in segments)


def check_rooms(sessions: Sequence[Dict], rooms, num_days: int,
                num_periods: int, break_after: Optional[int]) -> List[Dict]:
    failures: List[Dict] = []
    segments = teaching_segments(num_periods, break_after)
    room_week_periods = num_days * num_periods

    # 1) groups with no compatible room at all (list every one, not just the first)
    seen = set()
    by_type: Dict[str, List[Dict]] = defaultdict(list)
    for s in sessions:
        compat = [r for r in rooms if check_room_compatible(
            r.room_type, r.capacity, r.equipment_count, s["session_type"],
            s["group_size"], room_name=r.name, group_label=s["group_label"]).ok]
        if not compat:
            key = (s["group_key"], s["session_type"])
            if key not in seen:
                seen.add(key)
                kind = "lab" if s["session_type"] == "practical" else "theory"
                failures.append(_fail(
                    "NO_COMPATIBLE_ROOM",
                    f"'{s['group_label']}' has {s['group_size']} students but no "
                    f"{kind} room can hold them.",
                    f"Add a {kind} room with capacity ≥ {s['group_size']}"
                    + (" (and enough equipment)" if kind == "lab" else "")
                    + ", or split the group.",
                    group=s["group_label"], group_size=s["group_size"],
                    room_type=kind))
            continue
        by_type[s["session_type"]].append(dict(s, _compat=frozenset(r.id for r in compat)))

    # 2) aggregate capacity: for every distinct "set of usable rooms", all
    #    sessions restricted to a subset of those rooms must fit in them
    #    (Hall's condition over nested capacity thresholds).
    room_by_id = {r.id: r for r in rooms}
    for stype, items in by_type.items():
        kind = "lab" if stype == "practical" else "theory"
        compat_sets = sorted({it["_compat"] for it in items}, key=len, reverse=True)
        reported = False
        for cset in compat_sets:
            if reported:
                break
            inside = [it for it in items if it["_compat"] <= cset]
            need_periods = sum(it["length"] for it in inside)
            cap_periods = len(cset) * room_week_periods
            lengths = sorted({it["length"] for it in inside if it["length"] > 1})
            # Block geometry: blocks can't cross the break, so e.g. a 3+4
            # period day only fits 3 two-period blocks (6 of 7 periods).
            block_cap_msgs = []
            effective_cap = cap_periods
            for L in lengths:
                n_blocks = sum(1 for it in inside if it["length"] == L)
                per_room = _blocks_per_room_week(L, num_days, segments)
                # periods usable when every L-block is placed: L-blocks fill
                # floor(seg/L)*L of each segment; leftovers only take others
                if n_blocks > per_room * len(cset):
                    block_cap_msgs.append((L, n_blocks, per_room))
            names = sorted(room_by_id[i].name for i in cset)
            min_size = min(it["group_size"] for it in inside)
            size_note = "" if len(cset) == len([r for r in rooms if (r.room_type == "lab") == (kind == "lab")]) \
                else f" big enough for groups of {min_size}+"
            if block_cap_msgs:
                L, n_blocks, per_room = block_cap_msgs[0]
                hours = n_blocks * L
                cap_h = per_room * len(cset) * L
                extra = ceil(n_blocks / per_room) - len(cset)
                failures.append(_fail(
                    "ROOM_SHORTAGE",
                    f"{kind.title()} rooms are overbooked: {_plural(n_blocks, f'{L}-period block')} "
                    f"({hours} hours/week) need {kind} rooms{size_note}, but your "
                    f"{_plural(len(cset), kind + ' room')} can host at most {cap_h} hours "
                    f"({per_room} blocks per room per week"
                    + (" — blocks can't cross the lunch break)." if break_after else ")."),
                    f"Add at least {_plural(extra, kind + ' room')}, or reduce {kind} hours.",
                    room_type=kind, needed_hours=hours, available_hours=cap_h,
                    rooms=names[:30], extra_rooms_needed=extra,
                    capacity=max(it["group_size"] for it in inside)))
                reported = True
            elif need_periods > effective_cap:
                per_room_h = room_week_periods
                extra = ceil(need_periods / per_room_h) - len(cset)
                failures.append(_fail(
                    "ROOM_SHORTAGE",
                    f"{kind.title()} rooms are overbooked: classes need {need_periods} "
                    f"hours/week in {kind} rooms{size_note}, but your "
                    f"{_plural(len(cset), kind + ' room')} provide only {effective_cap}.",
                    f"Add at least {_plural(max(1, extra), kind + ' room')}, or reduce {kind} hours.",
                    room_type=kind, needed_hours=need_periods,
                    available_hours=effective_cap, rooms=names[:30],
                    extra_rooms_needed=max(1, extra),
                    capacity=max(it["group_size"] for it in inside)))
                reported = True
    return failures


# ------------------------------------------------------------ faculty checks
def _day_options(free: Sequence[bool], segments, max_consec: Optional[int],
                 block_len: int, lunch_window: Sequence[int] = ()) -> Dict[int, int]:
    """For one day: {n_blocks -> max single periods} achievable.

    Enumerates occupancy patterns (≤ 2^periods, tiny) that respect
    availability and the consecutive limit (reset at the lunch break), and
    counts how many `block_len` blocks fit inside runs that stay within a
    segment.
    """
    n = len(free)
    seg_of = {}
    for si, seg in enumerate(segments):
        for p in seg:
            seg_of[p] = si
    best: Dict[int, int] = {}
    limit = max_consec if max_consec and max_consec > 0 else n
    lunch_mask = 0
    for p in lunch_window:
        if 0 <= p < n:
            lunch_mask |= 1 << p
    for mask in range(1 << n):
        if lunch_mask and mask & lunch_mask == lunch_mask:
            continue  # flexible lunch: one window period must stay free
        ok = True
        run = 0
        prev = None
        runs: List[int] = []
        for p in range(n):
            if mask >> p & 1:
                if not free[p]:
                    ok = False
                    break
                if prev is not None and prev == p - 1 and seg_of[p] == seg_of[prev]:
                    run += 1
                else:
                    if run:
                        runs.append(run)
                    run = 1
                if run > limit:
                    ok = False
                    break
                prev = p
        if not ok:
            continue
        if run:
            runs.append(run)
        occupied = sum(runs)
        max_blocks = sum(r // block_len for r in runs) if block_len > 1 else 0
        for nb in range(max_blocks + 1):
            singles = occupied - nb * block_len
            if best.get(nb, -1) < singles:
                best[nb] = singles
    return best


def check_faculty(sessions: Sequence[Dict], faculty_unavailable: Dict,
                  faculty_names: Dict, days: Sequence[str], num_periods: int,
                  break_after: Optional[int], max_consecutive: Optional[int],
                  lunch_window: Sequence[int] = ()) -> List[Dict]:
    failures: List[Dict] = []
    segments = teaching_segments(num_periods, break_after)
    by_fac: Dict = defaultdict(list)
    for s in sessions:
        by_fac[s["faculty_id"]].append(s["length"])
    for fid, lengths in by_fac.items():
        name = faculty_names.get(fid) or f"Faculty #{fid}"
        long_lengths = sorted({L for L in lengths if L > 1})
        total = sum(lengths)
        unavail: Set[Tuple[str, int]] = set(faculty_unavailable.get(fid) or set())
        if len(long_lengths) > 1:
            block_len = 0  # mixed block lengths: only the total is checked
        else:
            block_len = long_lengths[0] if long_lengths else 1
        n_blocks = sum(1 for L in lengths if L == block_len) if block_len > 1 else 0
        singles = total - n_blocks * block_len
        # week DP: g[nb] = max singles achievable with nb blocks
        g = {0: 0}
        max_week_total = 0
        for d in days:
            free = [((d, p) not in unavail) for p in range(num_periods)]
            opts = _day_options(free, segments, max_consecutive, max(block_len, 1),
                                lunch_window)
            max_week_total += max(nb * max(block_len, 1) + sg for nb, sg in opts.items())
            ng: Dict[int, int] = {}
            for nb0, s0 in g.items():
                for nb1, s1 in opts.items():
                    k = nb0 + nb1
                    if k > n_blocks:
                        continue
                    if ng.get(k, -1) < s0 + s1:
                        ng[k] = s0 + s1
            g = ng or {0: 0}
        rules_txt = [f"{len(days)} working days × {num_periods} periods"]
        if lunch_window:
            rules_txt.append("one free lunch period a day")
        elif break_after:
            rules_txt.append("fixed lunch break")
        if max_consecutive:
            rules_txt.append(f"max {max_consecutive} periods in a row")
        limit_txt = ", ".join(rules_txt)
        if total > max_week_total:
            failures.append(_fail(
                "FACULTY_OVERLOAD",
                f"{name} is assigned {total} periods/week but can teach at most "
                f"{max_week_total} ({limit_txt}"
                f"{', excluding unavailable slots' if unavail else ''}).",
                (f"Move {total - max_week_total}+ periods to another teacher"
                 + (", add a working day or more periods" if total > len(days) * num_periods - (len(days) if lunch_window else 0) else
                    ", or relax 'max consecutive teaching' in Settings" if max_consecutive else
                    ", or add a working day / more periods") + "."),
                faculty_id=fid, faculty=name, assigned=total, max_possible=max_week_total))
            continue
        if block_len > 1 and (n_blocks not in g or g[n_blocks] < singles):
            # how many blocks fit at all?
            fit = max((k for k in g), default=0)
            failures.append(_fail(
                "FACULTY_OVERLOAD",
                f"{name} has {_plural(n_blocks, f'{block_len}-period lab block')} "
                f"({n_blocks * block_len} hours) plus {singles} single periods, but "
                f"({limit_txt}) they can fit at most {fit} such blocks a week"
                f"{' alongside their other classes' if singles else ''}.",
                f"Move {max(1, n_blocks - fit)}+ lab blocks to another teacher"
                + (", or relax 'max consecutive teaching' in Settings." if max_consecutive
                   else ", or add a working day / more periods."),
                faculty_id=fid, faculty=name, lab_blocks=n_blocks, max_blocks=fit,
                assigned=total))
    return failures


# ------------------------------------------------------------ section checks
def check_sections(sessions: Sequence[Dict], section_labels: Dict,
                   num_days: int, num_periods: int,
                   break_after: Optional[int], lunch_window: Sequence[int] = ()) -> List[Dict]:
    failures: List[Dict] = []
    theory: Dict = defaultdict(int)
    labs: Dict = defaultdict(lambda: defaultdict(int))
    for s in sessions:
        if s["session_type"] == "theory" and s["group_key"].startswith("section:"):
            theory[s["group_key"]] += s["length"]
        elif s.get("parent_section_key"):
            labs[s["parent_section_key"]][s["group_key"]] += s["length"]
    hn1_cap = hn1_weekly_capacity(num_periods, break_after, num_days)
    week = num_days * (num_periods - (1 if lunch_window else 0))
    for key in set(theory) | set(labs):
        label = section_labels.get(key) or key
        t = theory.get(key, 0)
        lab_max = max(labs[key].values()) if key in labs and labs[key] else 0
        if t > hn1_cap:
            failures.append(_fail(
                "SECTION_OVERLOAD",
                f"Section '{label}' has {t} theory periods/week, but with at most two "
                f"theory periods in a row it can hold only {hn1_cap}.",
                "Reduce theory hours for this section or add working days/periods.",
                section=label, theory=t, max_theory=hn1_cap))
        elif t + lab_max > week:
            failures.append(_fail(
                "SECTION_OVERLOAD",
                f"Section '{label}' needs {t} theory + {lab_max} lab periods = "
                f"{t + lab_max}/week, but a week only has {week} periods"
                + (" (after one lunch period a day)." if lunch_window else "."),
                "Reduce hours for this section or add working days/periods.",
                section=label, needed=t + lab_max, available=week))
    return failures


def run_precheck(sessions, rooms, faculty_unavailable, faculty_names,
                 section_labels, days, num_periods, break_after,
                 max_consecutive, lunch_window=()) -> List[Dict]:
    """All necessary-condition checks; [] means "worth running the solver"."""
    failures = []
    failures += check_rooms(sessions, rooms, len(days), num_periods, break_after)
    failures += check_faculty(sessions, faculty_unavailable, faculty_names,
                              days, num_periods, break_after, max_consecutive,
                              lunch_window)
    failures += check_sections(sessions, section_labels, len(days),
                               num_periods, break_after, lunch_window)
    # at most one lab of a subject per group per day
    labs = defaultdict(int)
    labels = {}
    for s in sessions:
        if s["session_type"] == "practical":
            labs[s["assignment_id"]] += 1
            labels[s["assignment_id"]] = s["group_label"]
    for aid, n in labs.items():
        if n > len(days):
            failures.append(_fail(
                "LABS_PER_WEEK",
                f"'{labels[aid]}' has {n} labs a week of the same subject, but only "
                f"{len(days)} working days (max one lab of a subject per group per day).",
                "Lower 'Labs / week' for this subject on the Subjects page.",
                group=labels[aid], labs_per_week=n, days=len(days)))
    return attach_options(failures, days=days, max_consecutive=max_consecutive)


_ALL_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def attach_options(failures, days=(), max_consecutive=None):
    """Give every problem concrete choices, so the user picks what to do
    (some apply with one click via /api/schedule/quick-fix)."""
    next_day = next((d for d in _ALL_DAYS if d not in days), None) if len(days) < 6 else None
    add_day = ({"label": f"Add {next_day} as a working day",
                "description": "Only classes that can't fit Monday-Friday go there; "
                               "everything else stays on weekdays.",
                "action": {"type": "add_day", "day": next_day}} if next_day else None)
    for f in failures:
        d = f.get("details", {})
        code = f.get("code")
        opts = []
        if code in ("ROOM_SHORTAGE", "NO_COMPATIBLE_ROOM"):
            kind = d.get("room_type", "lab")
            n = d.get("extra_rooms_needed", 1) or 1
            cap = d.get("capacity") or d.get("group_size") or 40
            opts.append({"label": f"Add {n} placeholder {kind} room{'s' if n > 1 else ''} (TBA)",
                         "description": "Creates rooms named TBA1, TBA2… for "
                                        f"{cap} students. Rename them when the real rooms are known.",
                         "action": {"type": "add_rooms", "room_type": kind, "count": n,
                                    "capacity": cap}})
            if code == "ROOM_SHORTAGE" and add_day:
                opts.append(add_day)
            opts.append({"label": f"Reduce {kind} hours",
                         "description": "Lower hours or labs per week for some subjects.",
                         "action": {"type": "link", "to": "/assignments"}})
        elif code == "FACULTY_OVERLOAD":
            who = d.get("faculty", "this teacher")
            opts.append({"label": f"Move some of {who}'s classes to another teacher",
                         "description": "Reassign on the Teaching Assignments page.",
                         "action": {"type": "link", "to": "/assignments"}})
            if max_consecutive:
                opts.append({"label": f"Allow {max_consecutive + 1} periods in a row",
                             "description": f"Raises the back-to-back limit from {max_consecutive} "
                                            f"to {max_consecutive + 1} for every teacher.",
                             "action": {"type": "set_max_consecutive",
                                        "value": max_consecutive + 1}})
            if add_day:
                opts.append(add_day)
        elif code == "SECTION_OVERLOAD":
            if add_day:
                opts.append(add_day)
            opts.append({"label": "Reduce this class's hours",
                         "description": "Lower hours on the Teaching Assignments page.",
                         "action": {"type": "link", "to": "/assignments"}})
        elif code == "LABS_PER_WEEK":
            opts.append({"label": "Lower labs per week", "description": "On the Subjects page.",
                         "action": {"type": "link", "to": "/subjects"}})
        if opts:
            d["options"] = opts
            f["details"] = d
    return failures


def summarize(failures: Iterable[Dict]) -> str:
    failures = list(failures)
    if not failures:
        return ""
    counts = defaultdict(int)
    for f in failures:
        counts[f["code"]] += 1
    parts = []
    if counts.get("ROOM_SHORTAGE") or counts.get("NO_COMPATIBLE_ROOM"):
        parts.append("not enough suitable rooms")
    if counts.get("FACULTY_OVERLOAD"):
        parts.append(f"{_plural(counts['FACULTY_OVERLOAD'], 'teacher')} overbooked")
    if counts.get("SECTION_OVERLOAD"):
        parts.append(f"{_plural(counts['SECTION_OVERLOAD'], 'section')} overbooked")
    return ("This timetable is impossible with the current data: "
            + ", ".join(parts) + ". Fix the items below and generate again.")
