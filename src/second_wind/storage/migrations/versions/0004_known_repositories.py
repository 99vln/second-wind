"""The repositories GitHub has listed, which are in doubt, and GitHub's time of the last full
pass (ADR-0006).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "known_repositories",
        sa.Column("repo_id", sa.Integer(), primary_key=True),
        sa.Column("full_name", sa.String(200), nullable=False),
        sa.Column("doubt", sa.String(16), nullable=True),
    )
    # What was read before this table existed is known too.
    op.execute(
        "INSERT INTO known_repositories (repo_id, full_name) "
        "SELECT repo_id, full_name FROM scanned_repositories"
    )
    # Left empty: a time of the PC's clock proves nothing.
    op.add_column("sync_state", sa.Column("last_full_scan_github_at", sa.DateTime()))


def downgrade() -> None:
    op.drop_column("sync_state", "last_full_scan_github_at")
    op.drop_table("known_repositories")
