"""Delete-all-data and replace-mode CSV imports."""
import io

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
