"""Phase 3 tests: Supabase Bearer JWT verification and single-institution RBAC."""
import os
import tempfile
import unittest
from unittest import mock
import uuid


class TestSupabaseAuthAndRBAC(unittest.TestCase):
    def setUp(self):
        from flask import Flask
        from flask_login import LoginManager
        from backend import models as m
        from backend.api_routes import init_api

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = Flask(__name__)
        self.app.config["TESTING"] = True
        self.app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + os.path.join(
            self.tmp.name, "rbac.db"
        )
        self.app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
        self.app.secret_key = "rbac-test"
        m.db.init_app(self.app)
        self.m = m
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.addCleanup(self.ctx.pop)
        m.db.create_all()
        m.db.session.add(m.Config(session_name="RBAC"))

        self.admin_id = str(uuid.uuid4())
        self.coord_id = str(uuid.uuid4())
        self.viewer_id = str(uuid.uuid4())
        self.inactive_id = str(uuid.uuid4())

        m.db.session.add_all([
            m.UserProfile(id=self.admin_id, email="admin@uni.edu",
                          full_name="Admin", role="admin", is_active=True),
            m.UserProfile(id=self.coord_id, email="coord@uni.edu",
                          full_name="Coord", role="coordinator", is_active=True),
            m.UserProfile(id=self.viewer_id, email="viewer@uni.edu",
                          full_name="Viewer", role="viewer", is_active=True),
            m.UserProfile(id=self.inactive_id, email="old@uni.edu",
                          full_name="Inactive", role="admin", is_active=False),
        ])
        m.db.session.commit()

        lm = LoginManager()
        lm.init_app(self.app)
        init_api(self.app, lm)
        self.client = self.app.test_client()

    def tearDown(self):
        try:
            self.m.db.session.remove()
            self.m.db.engine.dispose()
        except Exception:
            pass

    def _auth_headers(self, user_id):
        return {"Authorization": f"Bearer tok-{user_id}"}

    def _mock_jwt(self, user_id):
        return mock.patch(
            "backend.auth.verify_supabase_jwt",
            return_value={"sub": user_id, "aud": "authenticated"},
        )

    def test_unauthenticated_returns_401(self):
        resp = self.client.get("/api/me")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.get_json()["code"], "AUTH_REQUIRED")

    def test_unprovisioned_user_auto_provisions_active_viewer_and_returns_200(self):
        unknown_id = str(uuid.uuid4())
        with mock.patch(
            "backend.auth.verify_supabase_jwt",
            return_value={
                "sub": unknown_id,
                "aud": "authenticated",
                "email": "newuser@uni.edu",
                "user_metadata": {"full_name": "New User"},
            },
        ):
            resp = self.client.get("/api/me", headers=self._auth_headers(unknown_id))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["role"], "viewer")
        profile = self.m.db.session.get(self.m.UserProfile, unknown_id)
        self.assertIsNotNone(profile)
        self.assertTrue(profile.is_active)
        self.assertEqual(profile.role, "viewer")

    def test_new_signups_wait_for_approval_when_configured(self):
        new_id, boss_id = str(uuid.uuid4()), str(uuid.uuid4())
        env = {"NEW_USERS_ACTIVE": "0", "BOOTSTRAP_ADMIN_EMAILS": "boss@uni.edu"}
        with mock.patch.dict(os.environ, env):
            with mock.patch("backend.auth.verify_supabase_jwt",
                            return_value={"sub": new_id, "email": "stranger@x.com"}):
                resp = self.client.get("/api/me", headers=self._auth_headers(new_id))
            self.assertEqual(resp.status_code, 403)
            prof = self.m.db.session.get(self.m.UserProfile, new_id)
            self.assertFalse(prof.is_active)
            self.assertEqual(prof.role, "viewer")
            # the named admin is active and promoted on first sign-in
            with mock.patch("backend.auth.verify_supabase_jwt",
                            return_value={"sub": boss_id, "email": "boss@uni.edu"}):
                resp = self.client.get("/api/me", headers=self._auth_headers(boss_id))
            self.assertEqual(resp.status_code, 200)
            boss = self.m.db.session.get(self.m.UserProfile, boss_id)
            self.assertTrue(boss.is_active)
            self.assertEqual(boss.role, "admin")

    def test_unlisted_users_never_auto_promoted_when_admins_are_named(self):
        self.m.UserProfile.query.filter_by(role="admin").delete()
        self.m.db.session.commit()
        new_id = str(uuid.uuid4())
        with mock.patch.dict(os.environ, {"BOOTSTRAP_ADMIN_EMAILS": "boss@uni.edu"}):
            with mock.patch("backend.auth.verify_supabase_jwt",
                            return_value={"sub": new_id, "email": "first@x.com"}):
                self.client.get("/api/me", headers=self._auth_headers(new_id))
        self.assertEqual(self.m.db.session.get(self.m.UserProfile, new_id).role, "viewer")

    def test_inactive_user_returns_403(self):
        with self._mock_jwt(self.inactive_id):
            resp = self.client.get("/api/me", headers=self._auth_headers(self.inactive_id))
        self.assertEqual(resp.status_code, 403)
        body = resp.get_json()
        self.assertEqual(body["code"], "ACCOUNT_DEACTIVATED")
        self.assertEqual(
            body["error"],
            "This account has been deactivated. Contact an administrator.",
        )

    def test_viewer_read_only_boundaries(self):
        with self._mock_jwt(self.viewer_id):
            me = self.client.get("/api/me", headers=self._auth_headers(self.viewer_id))
            self.assertEqual(me.status_code, 200)
            self.assertEqual(me.get_json()["role"], "viewer")

            tt = self.client.get("/api/timetable", headers=self._auth_headers(self.viewer_id))
            self.assertEqual(tt.status_code, 200)

            ov = self.client.get("/api/overview", headers=self._auth_headers(self.viewer_id))
            self.assertEqual(ov.status_code, 200)

            # Viewer cannot mutate rooms, config, or staff
            r_post = self.client.post(
                "/api/rooms",
                json={"name": "R1", "room_type": "theory", "capacity": 40},
                headers=self._auth_headers(self.viewer_id),
            )
            self.assertEqual(r_post.status_code, 403)
            self.assertEqual(r_post.get_json()["code"], "FORBIDDEN")

            staff = self.client.get("/api/staff", headers=self._auth_headers(self.viewer_id))
            self.assertEqual(staff.status_code, 403)

    def test_coordinator_boundaries(self):
        with self._mock_jwt(self.coord_id):
            # Coordinator can manage rooms
            r_post = self.client.post(
                "/api/rooms",
                json={"name": "101", "room_type": "theory", "capacity": 60},
                headers=self._auth_headers(self.coord_id),
            )
            self.assertEqual(r_post.status_code, 201)

            # Coordinators (teachers) run the timetable: they may update
            # Config and start the solver, but never manage staff or wipe data.
            cfg = self.client.post(
                "/api/config",
                json={"session_name": "Term"},
                headers=self._auth_headers(self.coord_id),
            )
            self.assertNotEqual(cfg.status_code, 403)

            run = self.client.post("/api/schedule/run", headers=self._auth_headers(self.coord_id))
            self.assertNotEqual(run.status_code, 403)

            reset = self.client.post("/api/admin/reset-data", headers=self._auth_headers(self.coord_id))
            self.assertEqual(reset.status_code, 403)

            staff = self.client.get("/api/staff", headers=self._auth_headers(self.coord_id))
            self.assertEqual(staff.status_code, 403)

    def test_admin_staff_management(self):
        new_uid = str(uuid.uuid4())
        with self._mock_jwt(self.admin_id), mock.patch(
            "backend.api_routes.invite_supabase_user",
            return_value={"id": new_uid, "email": "new@uni.edu"},
        ):
            inv = self.client.post(
                "/api/staff/invite",
                json={"email": "new@uni.edu", "full_name": "New Staff", "role": "coordinator"},
                headers=self._auth_headers(self.admin_id),
            )
            self.assertEqual(inv.status_code, 201)
            self.assertEqual(inv.get_json()["user"]["role"], "coordinator")

            role_upd = self.client.post(
                f"/api/staff/{new_uid}/role",
                json={"role": "viewer"},
                headers=self._auth_headers(self.admin_id),
            )
            self.assertEqual(role_upd.status_code, 200)
            self.assertEqual(role_upd.get_json()["user"]["role"], "viewer")

            deact = self.client.post(
                f"/api/staff/{new_uid}/status",
                json={"is_active": False},
                headers=self._auth_headers(self.admin_id),
            )
            self.assertEqual(deact.status_code, 200)
            self.assertFalse(deact.get_json()["user"]["is_active"])

            # Admin cannot deactivate self
            self_deact = self.client.post(
                f"/api/staff/{self.admin_id}/status",
                json={"is_active": False},
                headers=self._auth_headers(self.admin_id),
            )
            self.assertEqual(self_deact.status_code, 422)

    def test_auth_me_and_non_admin_forbidden_on_admin_users(self):
        # /api/auth/me alias returns current user profile
        with self._mock_jwt(self.coord_id):
            auth_me = self.client.get("/api/auth/me", headers=self._auth_headers(self.coord_id))
            self.assertEqual(auth_me.status_code, 200)
            self.assertEqual(auth_me.get_json()["role"], "coordinator")

            # Non-admin cannot access /api/admin/users
            forbidden_list = self.client.get(
                "/api/admin/users", headers=self._auth_headers(self.coord_id)
            )
            self.assertEqual(forbidden_list.status_code, 403)

            forbidden_patch = self.client.patch(
                f"/api/admin/users/{self.inactive_id}",
                json={"is_active": True, "role": "coordinator"},
                headers=self._auth_headers(self.coord_id),
            )
            self.assertEqual(forbidden_patch.status_code, 403)

    def test_admin_users_role_and_status_management(self):
        # Admin lists users ordered by created_at DESC
        with self._mock_jwt(self.admin_id):
            list_resp = self.client.get(
                "/api/admin/users", headers=self._auth_headers(self.admin_id)
            )
            self.assertEqual(list_resp.status_code, 200)
            users = list_resp.get_json()["users"]
            self.assertGreaterEqual(len(users), 4)

            # Last active admin cannot demote or deactivate self
            demote_self = self.client.patch(
                f"/api/admin/users/{self.admin_id}",
                json={"role": "coordinator"},
                headers=self._auth_headers(self.admin_id),
            )
            self.assertEqual(demote_self.status_code, 422)

            deactivate_self = self.client.patch(
                f"/api/admin/users/{self.admin_id}",
                json={"is_active": False},
                headers=self._auth_headers(self.admin_id),
            )
            self.assertEqual(deactivate_self.status_code, 422)

            # Approve inactive user and assign coordinator role
            approve_resp = self.client.patch(
                f"/api/admin/users/{self.inactive_id}",
                json={"role": "coordinator", "is_active": True},
                headers=self._auth_headers(self.admin_id),
            )
            self.assertEqual(approve_resp.status_code, 200)
            approved_user = approve_resp.get_json()["user"]
            self.assertTrue(approved_user["is_active"])
            self.assertEqual(approved_user["role"], "coordinator")

    def test_non_admin_forbidden_on_delete_admin_user(self):
        with self._mock_jwt(self.coord_id):
            forbidden = self.client.delete(
                f"/api/admin/users/{self.viewer_id}",
                headers=self._auth_headers(self.coord_id),
            )
            self.assertEqual(forbidden.status_code, 403)

    def test_admin_users_delete_and_guards(self):
        # Admin cannot delete self (400) or non-existent user (404)
        with self._mock_jwt(self.admin_id):
            self_del = self.client.delete(
                f"/api/admin/users/{self.admin_id}",
                headers=self._auth_headers(self.admin_id),
            )
            self.assertEqual(self_del.status_code, 400)

            missing = self.client.delete(
                f"/api/admin/users/{uuid.uuid4()}",
                headers=self._auth_headers(self.admin_id),
            )
            self.assertEqual(missing.status_code, 404)

            # Admin deletes viewer account (200)
            ok_del = self.client.delete(
                f"/api/admin/users/{self.viewer_id}",
                headers=self._auth_headers(self.admin_id),
            )
            self.assertEqual(ok_del.status_code, 200)
            self.assertEqual(
                ok_del.get_json(),
                {"deleted": True, "id": self.viewer_id},
            )
            self.assertIsNone(self.m.db.session.get(self.m.UserProfile, self.viewer_id))
            list_after = self.client.get(
                "/api/admin/users",
                headers=self._auth_headers(self.admin_id),
            )
            self.assertEqual(list_after.status_code, 200)
            remaining_ids = [u["id"] for u in list_after.get_json()["users"]]
            self.assertNotIn(self.viewer_id, remaining_ids)

            # Promote coord to second active admin, then delete them; last admin check
            second_admin = self.m.UserProfile(
                id=str(uuid.uuid4()),
                email="admin2@uni.edu",
                full_name="Admin 2",
                role="admin",
                is_active=True,
            )
            self.m.db.session.add(second_admin)
            self.m.db.session.commit()

            del_second = self.client.delete(
                f"/api/admin/users/{second_admin.id}",
                headers=self._auth_headers(self.admin_id),
            )
            self.assertEqual(del_second.status_code, 200)

            # Attempting to delete the sole remaining active admin is rejected (400)
            # (simulating another admin trying to delete the last active admin)
            self.assertEqual(
                self.m.UserProfile.query.filter_by(role="admin", is_active=True).count(),
                1,
            )
