"""Feasibility pre-check, lunch-break consecutive reset, room pooling, room names."""
import unittest
from types import SimpleNamespace as NS

from backend.schedule_rules import check_faculty_consecutive, max_run_length
from backend.solver import precheck as pc
from backend.solver.runner import run_scheduler
from backend.validators import RoomNameError, normalize_room_name

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]


def _sess(fid, gkey, length, stype="theory", size=30, parent=None):
    return {"assignment_id": 1, "faculty_id": fid, "subject_id": 1,
            "session_type": stype, "group_key": gkey, "group_label": gkey,
            "group_size": size, "parent_section_key": parent,
            "length": length, "seq": 0}


def _room(i, rtype="theory", cap=60, eq=None, name=None):
    return NS(id=i, name=name or f"R{i}", room_type=rtype, capacity=cap,
              equipment_count=eq)


class TestBreakResetsConsecutive(unittest.TestCase):
    def test_run_resets_at_break(self):
        # periods 1,2 | lunch | 3,4 — not four in a row
        self.assertEqual(max_run_length({1, 2, 3, 4}), 4)
        self.assertEqual(max_run_length({1, 2, 3, 4}, break_after=3), 2)
        self.assertTrue(check_faculty_consecutive({1, 2, 3, 4}, 3, break_after=3).ok)
        self.assertFalse(check_faculty_consecutive({3, 4, 5, 6}, 3, break_after=3).ok)


class TestPrecheck(unittest.TestCase):
    def test_lab_room_shortage(self):
        labs = [_sess(i, f"labgroup:{i}", 2, "practical", 30, "section:1")
                for i in range(1, 40)]  # 39 two-hour blocks
        rooms = [_room(1, "lab", 40, 40)]  # 1 lab hosts 3 blocks/day*6 = 18
        f = pc.check_rooms(labs, rooms, 6, 7, 3)
        self.assertEqual(f[0]["code"], "ROOM_SHORTAGE")
        self.assertIn("extra_rooms_needed", f[0]["details"])
        self.assertEqual(f[0]["details"]["extra_rooms_needed"], 2)

    def test_no_room_big_enough(self):
        f = pc.check_rooms([_sess(1, "section:1", 1, size=200)],
                           [_room(1, cap=60)], 6, 7, 3)
        self.assertEqual(f[0]["code"], "NO_COMPATIBLE_ROOM")

    def test_teacher_with_too_many_lab_blocks(self):
        # max 3 in a row, break after 3 of 7 periods -> 2 lab blocks/day
        sessions = [_sess(9, f"labgroup:{i}", 2, "practical", 20, "section:1")
                    for i in range(13)]
        f = pc.check_faculty(sessions, {}, {9: "Dr. X"}, DAYS, 7, 3, 3)
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["code"], "FACULTY_OVERLOAD")
        self.assertEqual(f[0]["details"]["max_blocks"], 12)
        self.assertIn("Dr. X", f[0]["message"])

    def test_teacher_at_exact_capacity_passes(self):
        sessions = [_sess(9, f"labgroup:{i}", 2, "practical", 20, "section:1")
                    for i in range(12)]
        self.assertEqual(pc.check_faculty(sessions, {}, {}, DAYS, 7, 3, 3), [])

    def test_unavailability_reduces_capacity(self):
        unavail = {(d, p) for d in DAYS[1:] for p in range(7)}  # only Mon free
        sessions = [_sess(9, "section:1", 1) for _ in range(7)]
        f = pc.check_faculty(sessions, {9: unavail}, {}, DAYS, 7, 3, 3)
        self.assertEqual(f[0]["code"], "FACULTY_OVERLOAD")

    def test_feasible_data_has_no_problems(self):
        sessions = [_sess(1, "section:1", 1) for _ in range(10)]
        self.assertEqual(pc.run_precheck(sessions, [_room(1)], {}, {}, {},
                                         DAYS, 7, 3, 3), [])


class TestRoomPooling(unittest.TestCase):
    def test_pooled_rooms_get_distinct_concrete_rooms(self):
        # 3 sections need theory at the same time-heavy week; 3 identical rooms
        assignments = []
        for sid in (1, 2, 3):
            assignments.append(NS(
                id=sid, faculty_id=sid, subject_id=sid, session_type="theory",
                section_id=sid, lab_group_id=None, periods_per_week=20,
                block_length=1, specialization_id=None, lab_group=None,
                group_size=lambda: 50, group_label=lambda sid=sid: f"S{sid}",
                group_key=lambda sid=sid: f"section:{sid}"))
        rooms = [_room(i, cap=60) for i in (10, 11, 12)]
        status, placements, _ = run_scheduler(
            assignments, rooms, {}, DAYS, 7, 3, 3, time_limit_seconds=20)
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(len(placements), 60)
        seen = set()
        for p in placements:
            self.assertIn(p["room_id"], (10, 11, 12))
            for q in range(p["start_period"], p["start_period"] + p["length"]):
                key = (p["room_id"], p["day"], q)
                self.assertNotIn(key, seen, "room double-booked after pooling")
                seen.add(key)


class TestRoomNames(unittest.TestCase):
    def test_numbers_still_canonical(self):
        self.assertEqual(normalize_room_name("503 b"), "503-B")
        self.assertEqual(normalize_room_name("301"), "301")

    def test_descriptive_names_accepted(self):
        self.assertEqual(normalize_room_name("Room 101"), "Room 101")
        self.assertEqual(normalize_room_name("  CS   Lab 1 "), "CS Lab 1")
        self.assertEqual(normalize_room_name("seminar hall"), "Seminar Hall")

    def test_garbage_rejected(self):
        with self.assertRaises(RoomNameError):
            normalize_room_name("<script>")
        with self.assertRaises(RoomNameError):
            normalize_room_name("x" * 100)


if __name__ == "__main__":
    unittest.main()


class TestFlexibleLunch(unittest.TestCase):
    def _assignments(self, n_sections=2, ppw=20):
        out = []
        for sid in range(1, n_sections + 1):
            out.append(NS(
                id=sid, faculty_id=sid, subject_id=sid, session_type="theory",
                section_id=sid, lab_group_id=None, periods_per_week=ppw,
                block_length=1, specialization_id=None, lab_group=None,
                group_size=lambda: 50, group_label=lambda sid=sid: f"S{sid}",
                group_key=lambda sid=sid: f"section:{sid}"))
        return out

    def test_every_teacher_and_section_gets_a_lunch_period(self):
        window = [2, 3, 4]
        status, placements, _ = run_scheduler(
            self._assignments(), [_room(1), _room(2)], {}, DAYS[:5], 7,
            None, None, time_limit_seconds=20, lunch_window=window)
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        busy = {}
        for p in placements:
            for q in range(p["start_period"], p["start_period"] + p["length"]):
                busy.setdefault((p["assignment_id"], p["day"]), set()).add(q)
        for periods in busy.values():
            self.assertFalse(set(window) <= periods, "no free lunch period")

    def test_lunch_makes_full_week_impossible_and_precheck_says_so(self):
        # a teacher with 35 periods in a 5x7 week: fits only without lunch
        sessions = [_sess(1, f"labgroup:{i}", 1, "practical", 20, "section:1")
                    for i in range(35)]
        f = pc.check_faculty(sessions, {}, {1: "T"}, DAYS[:5], 7, None, None,
                             lunch_window=[2, 3, 4])
        self.assertEqual([x["code"] for x in f], ["FACULTY_OVERLOAD"])
        self.assertIn("lunch", f[0]["message"])
        self.assertEqual(pc.check_faculty(sessions, {}, {}, DAYS[:5], 7, None, None), [])
        # a section whose labs fill every period loses its lunch too
        labs = [_sess(1, "labgroup:1", 1, "practical", 20, "section:1")
                for _ in range(35)]
        f = pc.check_sections(labs, {"section:1": "S1"}, 5, 7, None,
                              lunch_window=[2, 3, 4])
        self.assertEqual([x["code"] for x in f], ["SECTION_OVERLOAD"])

    def test_validator_blocks_move_that_removes_last_lunch_period(self):
        from backend import schedule_validator as sv
        snap = sv.ScheduleSnapshot(days=["Mon"], num_periods=7,
                                   lunch_window=[2, 3])
        snap.rooms[1] = {"name": "R1", "room_type": "theory", "capacity": 60,
                         "equipment_count": None}
        snap.faculty_occ[(5, "Mon", 2)] = 1
        res = sv.validate_candidate(snap, session_type="theory",
                                    group_key="section:9", group_label="S9",
                                    group_size=30, faculty_id=5, day="Mon",
                                    start_period=3, length=1, room_id=1)
        self.assertIn("LUNCH_BREAK", {r.code for r in res})
        ok = sv.validate_candidate(snap, session_type="theory",
                                   group_key="section:9", group_label="S9",
                                   group_size=30, faculty_id=5, day="Mon",
                                   start_period=5, length=1, room_id=1)
        self.assertEqual(ok, [])


class TestBestEffort(unittest.TestCase):
    def test_overfull_week_places_what_fits_and_reports_the_rest(self):
        # one teacher, 12 periods of demand, but only one 7-period day
        a = NS(id=1, faculty_id=1, subject_id=1, session_type="theory",
               section_id=1, lab_group_id=None, periods_per_week=12,
               block_length=1, specialization_id=None, lab_group=None,
               group_size=lambda: 30, group_label=lambda: "S1",
               group_key=lambda: "section:1")
        status, placements, info = run_scheduler(
            [a], [_room(1)], {}, ["Mon"], 7, None, None,
            time_limit_seconds=10, allow_unplaced=True)
        self.assertEqual(status, "PARTIAL")
        self.assertEqual(len(placements), 5)  # max 2 theory in a row -> 5/day
        self.assertEqual(info["unplaced"][0]["missing_periods"], 7)

    def test_best_effort_places_everything_when_it_fits(self):
        a = NS(id=1, faculty_id=1, subject_id=1, session_type="theory",
               section_id=1, lab_group_id=None, periods_per_week=4,
               block_length=1, specialization_id=None, lab_group=None,
               group_size=lambda: 30, group_label=lambda: "S1",
               group_key=lambda: "section:1")
        status, placements, _ = run_scheduler(
            [a], [_room(1)], {}, DAYS, 7, None, None,
            time_limit_seconds=10, allow_unplaced=True)
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(len(placements), 4)


class TestRoomPacking(unittest.TestCase):
    def test_classes_fill_one_room_instead_of_spreading(self):
        assignments = []
        for sid in (1, 2, 3):
            assignments.append(NS(
                id=sid, faculty_id=sid, subject_id=sid, session_type="theory",
                section_id=sid, lab_group_id=None, periods_per_week=4,
                block_length=1, specialization_id=None, lab_group=None,
                group_size=lambda: 40, group_label=lambda sid=sid: f"S{sid}",
                group_key=lambda sid=sid: f"section:{sid}"))
        # three different rooms (no pooling) — 12 periods fit in one room
        rooms = [_room(1, cap=60), _room(2, cap=70), _room(3, cap=80)]
        status, placements, _ = run_scheduler(
            assignments, rooms, {}, DAYS[:5], 7, None, None, time_limit_seconds=20)
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual({p["room_id"] for p in placements}, {1},
                         "should pack into the smallest single room")


class TestLabRules(unittest.TestCase):
    def _lab(self, aid, fid, group, section, labs):
        return NS(id=aid, faculty_id=fid, subject_id=aid, session_type="practical",
                  section_id=None, lab_group_id=group, periods_per_week=2 * labs,
                  block_length=2, specialization_id=None,
                  lab_group=NS(id=group, name=f"G{group}", student_count=20, section_id=section),
                  group_size=lambda: 20, group_label=lambda g=group: f"G{g}",
                  group_key=lambda g=group: f"labgroup:{g}")

    def test_two_labs_of_a_subject_land_on_different_days(self):
        status, placements, _ = run_scheduler(
            [self._lab(1, 1, 1, 1, 2)], [_room(1, "lab", 40, 40)], {}, DAYS[:5], 7,
            None, None, time_limit_seconds=10)
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(len({p["day"] for p in placements}), 2)

    def test_groups_rotate_through_different_labs_in_parallel(self):
        # section 1 has G1, G2; two lab subjects with different teachers.
        a = [self._lab(1, 1, 1, 1, 1), self._lab(2, 2, 2, 1, 1),   # subj A: G1, G2
             self._lab(3, 3, 1, 1, 1), self._lab(4, 4, 2, 1, 1)]   # subj B: G1, G2
        a[1].subject_id = a[0].subject_id = 10
        a[2].subject_id = a[3].subject_id = 20
        rooms = [_room(1, "lab", 40, 40), _room(2, "lab", 41, 41)]
        status, placements, _ = run_scheduler(a, rooms, {}, DAYS[:5], 7, None, None,
                                              time_limit_seconds=15)
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        slots = {}
        for p in placements:
            slots.setdefault((p["day"], p["start_period"]), []).append(p["assignment_id"])
        # 4 group-labs in exactly 2 shared time slots: G1 and G2 in parallel
        self.assertEqual(len(slots), 2)
        for ids in slots.values():
            self.assertEqual(len(ids), 2)
