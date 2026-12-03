"""Revision 7d_elective_sections — mark a class (section) as an elective."""
from backend.migrations.versions._helpers import ensure_column

revision = "7d_elective_sections"
down_revision = "7c_flexible_lunch"
description = "Section.is_elective: elective/track classes drawn from a year's regular classes"


def upgrade(conn):
    ensure_column(conn, "section", "is_elective",
                  "ALTER TABLE section ADD COLUMN is_elective BOOLEAN NOT NULL DEFAULT FALSE")


def downgrade(conn):
    from backend.migrations.versions._helpers import exec_sql
    exec_sql(conn, "ALTER TABLE section DROP COLUMN is_elective")
