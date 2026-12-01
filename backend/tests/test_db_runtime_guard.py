"""Runtime database enforcement & test safety guard tests."""
import os
import unittest

from backend.app import create_app


class TestDatabaseRuntimeGuards(unittest.TestCase):
    def test_non_testing_mode_requires_database_url(self):
        with self.assertRaises(RuntimeError) as ctx:
            create_app(testing=False, database_url="")
        self.assertIn("DATABASE_URL is required", str(ctx.exception))

    def test_non_testing_mode_rejects_sqlite(self):
        with self.assertRaises(RuntimeError) as ctx:
            create_app(testing=False, database_url="sqlite:///local.db")
        self.assertIn("SQLite is not supported", str(ctx.exception))

    def test_testing_mode_rejects_supabase_direct_url(self):
        with self.assertRaises(RuntimeError) as ctx:
            create_app(
                testing=True,
                database_url="postgresql://postgres:secret@db.abc.supabase.co:5432/postgres",
            )
        self.assertIn("must never connect to a Supabase", str(ctx.exception))

    def test_testing_mode_rejects_supabase_pooler_url(self):
        with self.assertRaises(RuntimeError) as ctx:
            create_app(
                testing=True,
                database_url="postgresql://postgres.abc:secret@aws-0-ap-south-1.pooler.supabase.com:5432/postgres",
            )
        self.assertIn("must never connect to a Supabase", str(ctx.exception))

    def test_testing_mode_uses_in_memory_sqlite_without_instance_dir(self):
        app = create_app(testing=True, database_url="")
        try:
            self.assertEqual(app.config["SQLALCHEMY_DATABASE_URI"], "sqlite:///:memory:")
            backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            self.assertFalse(os.path.exists(os.path.join(backend_dir, "instance")))
        finally:
            from backend.models import db
            with app.app_context():
                db.session.remove()
                db.engine.dispose()

    def test_root_and_health_endpoints_return_200_without_auth(self):
        app = create_app(testing=True, database_url="")
        try:
            client = app.test_client()
            for path in ("/", "/health"):
                resp = client.get(path)
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(
                    resp.get_json(),
                    {"status": "ok", "service": "UniSchedule API"},
                )
        finally:
            from backend.models import db
            with app.app_context():
                db.session.remove()
                db.engine.dispose()
