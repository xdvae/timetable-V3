"""Revision 7c_flexible_lunch — flexible lunch break + optional teaching cap."""
from backend.migrations.versions._helpers import ensure_column, exec_sql, dialect_name

revision = "7c_flexible_lunch"
down_revision = "7b_solver_run_result"
description = "Config: lunch_mode (flexible/fixed/none), lunch_window; nullable max consecutive"


def upgrade(conn):
    ensure_column(conn, "config", "lunch_mode",
                  "ALTER TABLE config ADD COLUMN lunch_mode VARCHAR(20)")
    ensure_column(conn, "config", "lunch_window",
                  "ALTER TABLE config ADD COLUMN lunch_window TEXT")
    # Existing installs keep their behaviour: a configured break stays fixed.
    # Only rows from before this revision (lunch_mode still unset); never
    # overwrite a choice already made (e.g. a brand-new install's default).
    exec_sql(conn, "UPDATE config SET lunch_mode = 'fixed' WHERE lunch_mode IS NULL "
                   "AND break_after_periods IS NOT NULL AND break_after_periods > 0")
    exec_sql(conn, "UPDATE config SET lunch_mode = 'none' WHERE lunch_mode IS NULL "
                   "AND (break_after_periods IS NULL OR break_after_periods = 0)")
    exec_sql(conn, "UPDATE config SET lunch_window = '2,3,4' WHERE lunch_window IS NULL")
    if dialect_name(conn) == "postgresql":
        exec_sql(conn, "ALTER TABLE config ALTER COLUMN max_consecutive_teaching DROP NOT NULL")


def downgrade(conn):
    exec_sql(conn, "ALTER TABLE config DROP COLUMN lunch_window")
    exec_sql(conn, "ALTER TABLE config DROP COLUMN lunch_mode")
