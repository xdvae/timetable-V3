"""Delete-all-data and replace-mode CSV imports."""
import io
import unittest

from backend.tests.test_errors_6q import Errors6QBase

WORKLOAD = (
    "program,year_label,section,total_students,faculty_name,subject_code,"
    "subject_name,session_type,periods_per_week,block_length\n"
    "MCA,Sem 1,A,40,Dr New,MC1,Algorithms,theory,3,1\n"
)
ROOMS = "name,room_type,capacity\nRoom 9,theory,60\nCS Lab 1,lab,40\n"


class TestDataReset(Errors6QBase):
    def _post_file(self, path, text, mode):
        return self.client.post(path, data={"mode": mode, "file": (io.BytesIO(text.encode()), "x.csv")},
                                content_type="multipart/form-data")

    def test_reset_requires_confirmation(self):
        r = self.client.post("/api/admin/reset-data", json={"scope": "all"})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.m.Room.query.count(), 1)

    def test_reset_all_keeps_settings(self):
        sc = self.m.ScheduledClass(assignment_id=1, day="Mon", start_period=0,
                                   length=1, room_id=1)
        self.m.db.session.add(sc)
        self.m.db.session.commit()
        r = self.client.post("/api/admin/reset-data", json={"scope": "all", "confirm": "DELETE"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        for model in ("Room", "Faculty", "Program", "Section", "Subject",
                      "TeachingAssignment", "ScheduledClass", "Enrollment"):
            self.assertEqual(getattr(self.m, model).query.count(), 0, model)
        self.assertEqual(self.m.Config.query.count(), 1)

    def test_reset_blocked_while_generating(self):
        self.m.db.session.add(self.m.SolverRun(status="running"))
        self.m.db.session.commit()
        r = self.client.post("/api/admin/reset-data", json={"scope": "all", "confirm": "DELETE"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.m.Room.query.count(), 1)

    def test_workload_replace_removes_old_data_keeps_rooms(self):
        r = self._post_file("/api/import/workload", WORKLOAD, "replace")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual([f.name for f in self.m.Faculty.query.all()], ["Dr New"])
        self.assertEqual([p.name for p in self.m.Program.query.all()], ["MCA"])
        self.assertEqual(self.m.TeachingAssignment.query.count(), 1)
        self.assertEqual(self.m.Room.query.count(), 1)

    def test_workload_merge_keeps_old_data(self):
        r = self._post_file("/api/import/workload", WORKLOAD, "merge")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.m.Faculty.query.count(), 3)

    def test_bad_file_in_replace_mode_keeps_existing_data(self):
        r = self._post_file("/api/import/workload", "program\nonly\n", "replace")
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.m.Faculty.query.count(), 2)
        self.assertEqual(self.m.TeachingAssignment.query.count(), 2)

    def test_rooms_replace(self):
        r = self._post_file("/api/import/rooms", ROOMS, "replace")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(sorted(x.name for x in self.m.Room.query.all()), ["CS Lab 1", "Room 9"])


class TestLabHoursSplit(Errors6QBase):
    def test_section_lab_hours_are_split_across_groups(self):
        csv_text = (
            "program,year_label,section,total_students,faculty_name,subject_code,"
            "subject_name,session_type,periods_per_week,block_length\n"
            "BTech,Sem 4,A,62,Dr Lab,L1,DB Lab,practical,4,2\n"
            "BTech,Sem 4,A,62,Dr Lab,L2,Net Lab,practical,4,2\n"
            "BTech,Sem 2,D,27,Dr Lab,L3,Web Lab,practical,2,2\n"
        )
        r = self.client.post("/api/import/workload",
                             data={"mode": "replace", "file": (io.BytesIO(csv_text.encode()), "w.csv")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        rows = self.m.TeachingAssignment.query.all()
        # teacher total equals the sheet: 4 + 4 + 2 contact hours
        self.assertEqual(sum(a.periods_per_week for a in rows), 10)
        # 62 students -> 2 lab groups, each gets one 2-hour block per lab
        self.assertTrue(all(a.periods_per_week == 2 for a in rows))
        self.assertEqual(self.m.LabGroup.query.count(), 3)


class TestLabsPerWeek(Errors6QBase):
    def test_set_labs_per_week_updates_every_lab_group(self):
        csv_text = (
            "program,year_label,section,total_students,faculty_name,subject_code,"
            "subject_name,session_type,periods_per_week,block_length\n"
            "BTech,Sem 4,A,62,Dr Lab,L1,DB Lab,practical,4,2\n"
            "BTech,Sem 4,A,62,Dr Th,T1,DB,theory,3,1\n"
        )
        self.client.post("/api/import/workload",
                         data={"mode": "replace", "file": (io.BytesIO(csv_text.encode()), "w.csv")},
                         content_type="multipart/form-data")
        subs = {s["code"]: s for s in self.client.get("/api/subjects").get_json()["subjects"]}
        self.assertTrue(subs["L1"]["is_lab"])
        self.assertFalse(subs["T1"]["is_lab"])
        self.assertEqual(subs["L1"]["labs_per_week"], 1)
        r = self.client.post(f"/api/subjects/{subs['L1']['id']}/labs", json={"labs_per_week": 2})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        labs = self.m.TeachingAssignment.query.filter_by(session_type="practical").all()
        self.assertEqual(len(labs), 2)
        self.assertTrue(all(a.periods_per_week == 4 and a.block_length == 2 for a in labs))
        # theory subject refuses
        r = self.client.post(f"/api/subjects/{subs['T1']['id']}/labs", json={"labs_per_week": 1})
        self.assertEqual(r.status_code, 422)


class TestExplicitLabGroupsAndElectives(Errors6QBase):
    CSV = (
        "program,year_label,section,total_students,lab_groups,faculty_name,subject_code,"
        "subject_name,session_type,periods_per_week,block_length,lab_group,elective\n"
        "BCA,Sem 6,A,60,2,Dr Net,N1,Net Lab,practical,4,2,,\n"
        "BCA,Sem 6,A,60,2,Ms G1,MP,Major Project,practical,2,2,G1,\n"
        "BCA,Sem 6,A,60,2,Mr G2,MP,Major Project,practical,2,2,G2,\n"
        "BCA,Sem 6,A,60,2,Mr PC,PC,PC Assembly,practical,2,2,all,\n"
        "BCA,Sem 6,Elective Cyber,30,1,Ms E,E1,Cyber,theory,3,1,,yes\n"
    )

    def _import(self):
        r = self.client.post("/api/import/workload",
                             data={"mode": "replace", "file": (io.BytesIO(self.CSV.encode()), "w.csv")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return r.get_json()

    def test_lab_group_columns(self):
        self._import()
        m = self.m
        sec = m.Section.query.filter_by(name="A").join(m.Enrollment).filter(
            m.Enrollment.year_label == "Sem 6").one()
        groups = m.LabGroup.query.filter_by(section_id=sec.id).order_by(m.LabGroup.id).all()
        self.assertEqual([g.student_count for g in groups], [30, 30])
        mp = {a.faculty.name: a.lab_group_id for a in m.TeachingAssignment.query.join(m.Subject)
              .filter(m.Subject.code == "MP")}
        self.assertEqual(mp, {"Ms G1": groups[0].id, "Mr G2": groups[1].id})
        pc = m.TeachingAssignment.query.join(m.Subject).filter(m.Subject.code == "PC").one()
        self.assertEqual((pc.section_id, pc.lab_group_id, pc.periods_per_week), (sec.id, None, 2))
        net = m.TeachingAssignment.query.join(m.Subject).filter(m.Subject.code == "N1").all()
        self.assertEqual(sorted(a.periods_per_week for a in net), [2, 2])
        el = m.Section.query.filter_by(name="Elective Cyber").one()
        self.assertTrue(el.is_elective)
        self.assertFalse(sec.is_elective)


class TestElectiveSolver(unittest.TestCase):
    def test_elective_never_overlaps_its_years_regular_classes(self):
        from types import SimpleNamespace as NS
        from backend.solver.runner import run_scheduler

        def th(aid, fid, sec, n, ppw, elective):
            return NS(id=aid, faculty_id=fid, subject_id=aid, session_type="theory",
                      section_id=sec, lab_group_id=None, periods_per_week=ppw,
                      block_length=1, specialization_id=None, lab_group=None,
                      cohort_id=1, is_elective=elective,
                      group_size=lambda n=n: n, group_label=lambda s=sec: f"S{s}",
                      group_key=lambda s=sec: f"section:{s}")
        asg = [th(1, 1, 1, 30, 3, False), th(2, 2, 2, 30, 3, False),
               th(3, 3, 3, 20, 2, True), th(4, 4, 4, 20, 2, True)]
        rooms = [NS(id=i, name=str(i), room_type="theory", capacity=60, equipment_count=None)
                 for i in range(1, 5)]
        status, pl, _ = run_scheduler(asg, rooms, {}, ["Mon"], 6, None, None,
                                      time_limit_seconds=15)
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        slots = {}
        for p in pl:
            slots.setdefault(p["start_period"], set()).add(p["assignment_id"] in (3, 4))
        for kinds in slots.values():
            self.assertEqual(len(kinds), 1, slots)  # never elective + regular together


class TestAutoSectionsAndGroups(Errors6QBase):
    def test_blank_section_splits_year_and_groups_by_40(self):
        csv_text = (
            "program,year_label,section,total_students,faculty_name,subject_code,"
            "subject_name,session_type,periods_per_week,block_length\n"
            "BCA,Sem 5,,230,Dr A,T1,Theory,theory,3,1\n"
            "BCA,Sem 5,,230,Dr B,L1,Lab,practical,2,2\n"
        )
        r = self.client.post("/api/import/workload",
                             data={"mode": "replace", "file": (io.BytesIO(csv_text.encode()), "w.csv")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        m = self.m
        secs = (m.Section.query.join(m.Enrollment).filter(m.Enrollment.year_label == "Sem 5")
                .order_by(m.Section.name).all())
        self.assertEqual([(s.name, s.student_count) for s in secs],
                         [("BCA Sem 5 A", 77), ("BCA Sem 5 B", 77), ("BCA Sem 5 C", 76)])
        for s in secs:
            groups = m.LabGroup.query.filter_by(section_id=s.id).all()
            self.assertEqual(len(groups), 2)
            self.assertTrue(all(g.student_count <= 40 for g in groups))
        labs = m.TeachingAssignment.query.filter_by(session_type="practical").all()
        self.assertEqual(len(labs), 6)  # every group gets its own 2-hour lab
        self.assertTrue(all(a.periods_per_week == 2 for a in labs))


class TestHomeRoomPlan(unittest.TestCase):
    def test_every_class_gets_a_room_that_fits_sharing_only_when_needed(self):
        from types import SimpleNamespace as NS
        from backend.home_rooms import plan_home_rooms
        secs = [NS(id=i, student_count=n, is_elective=e, preferred_theory_room_id=None)
                for i, n, e in [(1, 75, False), (2, 70, False), (3, 35, False), (4, 30, True)]]
        rooms = [NS(id=10, room_type="theory", capacity=80), NS(id=11, room_type="theory", capacity=40),
                 NS(id=12, room_type="lab", capacity=40)]
        plan = plan_home_rooms(secs, {1: 12, 2: 10, 3: 8, 4: 3}, rooms, 35)
        self.assertEqual(plan[3], 11)          # small class -> small room
        self.assertEqual(plan[1], 10)          # big class -> big room
        self.assertEqual(plan[2], 10)          # shares the only big room (12+10 <= 28)
        self.assertNotIn(4, plan)              # electives get none


class TestPrecheckOptionsAndQuickFix(Errors6QBase):
    def test_options_attached(self):
        from backend.solver.precheck import attach_options
        f = attach_options([{"code": "ROOM_SHORTAGE", "message": "x",
                             "details": {"room_type": "lab", "extra_rooms_needed": 2, "capacity": 40}},
                            {"code": "FACULTY_OVERLOAD", "message": "y", "details": {"faculty": "Ms X"}}],
                           days=["Mon", "Tue", "Wed", "Thu", "Fri"], max_consecutive=3)
        acts = [o["action"]["type"] for o in f[0]["details"]["options"]]
        self.assertEqual(acts[0], "add_rooms")
        self.assertIn("add_day", acts)
        acts = [o["action"] for o in f[1]["details"]["options"]]
        self.assertIn({"type": "set_max_consecutive", "value": 4}, acts)

    def test_quick_fix_actions(self):
        r = self.client.post("/api/schedule/quick-fix", json={"action": {
            "type": "add_rooms", "room_type": "lab", "count": 2, "capacity": 40}})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        names = {x.name for x in self.m.Room.query.all()}
        self.assertTrue({"TBA1", "TBA2"} <= names)
        r = self.client.post("/api/schedule/quick-fix", json={"action": {
            "type": "set_max_consecutive", "value": 4}})
        self.assertEqual(self.m.Config.query.first().max_consecutive_teaching, 4)
        r = self.client.post("/api/schedule/quick-fix", json={"action": {"type": "add_day", "day": "Sat"}})
        self.assertIn("Sat", self.m.Config.query.first().day_list())


class TestSoftLunch(unittest.TestCase):
    def test_lunch_skipped_only_when_needed(self):
        from types import SimpleNamespace as NS
        from backend.solver.runner import run_scheduler

        def th(aid, ppw):
            return NS(id=aid, faculty_id=aid, subject_id=aid, session_type="theory",
                      section_id=1, lab_group_id=None, periods_per_week=ppw, block_length=1,
                      specialization_id=None, lab_group=None,
                      group_size=lambda: 30, group_label=lambda: "S1",
                      group_key=lambda: "section:1")
        rooms = [NS(id=1, name="1", room_type="theory", capacity=60, equipment_count=None)]
        # 1 day x 2 periods, both can be lunch, section needs both -> skip lunch
        hard = run_scheduler([th(1, 1), th(2, 1)], rooms, {}, ["Mon"], 2, None, None,
                             lunch_window=[0, 1], time_limit_seconds=10)
        self.assertEqual(hard[0], "INFEASIBLE")
        soft = run_scheduler([th(1, 1), th(2, 1)], rooms, {}, ["Mon"], 2, None, None,
                             lunch_window=[0, 1], lunch_soft=True, time_limit_seconds=10)
        self.assertIn(soft[0], ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(len(soft[1]), 2)
        # with room to spare, lunch is kept (the free period lands in the window)
        ok = run_scheduler([th(1, 1)], rooms, {}, ["Mon"], 3, None, None,
                           lunch_window=[0, 1], lunch_soft=True, time_limit_seconds=10)
        self.assertNotEqual({p["start_period"] for p in ok[1]} & {0, 1}, {0, 1})


class TestBalancedObjective(unittest.TestCase):
    def _th(self, aid, fid, sec, ppw):
        from types import SimpleNamespace as NS
        return NS(id=aid, faculty_id=fid, subject_id=aid, session_type="theory",
                  section_id=sec, lab_group_id=None, periods_per_week=ppw, block_length=1,
                  specialization_id=None, lab_group=None,
                  group_size=lambda: 30, group_label=lambda s=sec: f"S{s}",
                  group_key=lambda s=sec: f"section:{s}")

    def _rooms(self):
        from types import SimpleNamespace as NS
        return [NS(id=1, name="1", room_type="theory", capacity=60, equipment_count=None)]

    def test_saturday_unused_when_weekdays_fit_and_light_class_comes_fewer_days(self):
        from backend.solver.runner import run_scheduler
        days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
        asg = [self._th(1, 1, 1, 2), self._th(2, 2, 1, 2)]  # 4 lectures, 2 teachers
        st, pl, _ = run_scheduler(asg, self._rooms(), {}, days, 7, None, None,
                                  time_limit_seconds=20, objective_style="balanced")
        self.assertIn(st, ("OPTIMAL", "FEASIBLE"))
        self.assertNotIn("Sat", {p["day"] for p in pl})
        self.assertLessEqual(len({p["day"] for p in pl}), 2)  # not one lecture a day

    def test_saturday_only_for_overflow(self):
        from backend.solver.runner import run_scheduler
        days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
        # one teacher, 2 periods a day max (2 in a row then must stop: 3-period day) -> 12 > 10
        asg = [self._th(1, 1, 1, 6), self._th(2, 1, 2, 6)]
        st, pl, _ = run_scheduler(asg, self._rooms() * 1, {}, days, 3, None, 2,
                                  time_limit_seconds=20, objective_style="balanced")
        self.assertIn(st, ("OPTIMAL", "FEASIBLE"))
        sat = sum(p["length"] for p in pl if p["day"] == "Sat")
        self.assertEqual(sat, 2)  # exactly the overflow


class TestPlaceholderTeachers(Errors6QBase):
    def _seed(self):
        csv_text = (
            "program,year_label,section,total_students,faculty_name,subject_code,"
            "subject_name,session_type,periods_per_week,block_length\n"
            "BCA,Sem 2,A,30,Ms X,T1,Theory One,theory,3,1\n"
            "BCA,Sem 2,A,30,Ms X,T2,Theory Two,theory,2,1\n"
            "BCA,Sem 2,A,30,NF1,T3,Theory Three,theory,2,1\n"
        )
        self.client.post("/api/import/workload",
                         data={"mode": "replace", "file": (io.BytesIO(csv_text.encode()), "w.csv")},
                         content_type="multipart/form-data")
        m = self.m
        return m.Faculty.query.filter_by(name="Ms X").one()

    def test_assignment_to_new_placeholder(self):
        x = self._seed()
        a = self.m.TeachingAssignment.query.filter_by(faculty_id=x.id).first()
        r = self.client.post(f"/api/assignments/{a.id}/to-placeholder", json={})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(self.m.db.session.get(self.m.TeachingAssignment, a.id).faculty.name, "NF2")

    def test_teacher_leaves_classes_go_to_placeholder(self):
        x = self._seed()
        r = self.client.post(f"/api/faculty/{x.id}/replace-with-placeholder", json={"delete": True})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertIsNone(self.m.Faculty.query.filter_by(name="Ms X").first())
        nf = self.m.Faculty.query.filter_by(name="NF2").one()
        self.assertEqual(self.m.TeachingAssignment.query.filter_by(faculty_id=nf.id).count(), 2)

    def test_delete_teacher_with_classes_hands_them_over(self):
        x = self._seed()
        r = self.client.post(f"/api/faculty/{x.id}/delete")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(self.m.TeachingAssignment.query.count(), 3)
