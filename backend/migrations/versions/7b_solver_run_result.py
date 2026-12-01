"""Revision 7b_solver_run_result — persist background generation outcomes."""
from backend.migrations.versions._helpers import ensure_column, exec_sql

revision = "7b_solver_run_result"
down_revision = "7a_multi_staff_supabase"
description = "Background generation: solver_runs.result_json"


def upgrade(conn):
    ensure_column(conn, "solver_runs", "result_json",
                  "ALTER TABLE solver_runs ADD COLUMN result_json TEXT")


def downgrade(conn):
    exec_sql(conn, "ALTER TABLE solver_runs DROP COLUMN result_json")
