"""Commit events, outcomes and the sync cursor (ADR-0002).

Revision ID: 0001
Revises:
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "commit_events",
        sa.Column("sha", sa.String(64), primary_key=True),
        sa.Column("repo_id", sa.Integer(), nullable=False),
        sa.Column("repo_full_name", sa.String(200), nullable=False),
        sa.Column("author_date", sa.DateTime(), nullable=False),
        sa.Column("parent_count", sa.Integer(), nullable=False),
        sa.Column("author_login", sa.String(100), nullable=True),
        sa.Column("author_is_bot", sa.Boolean(), nullable=False),
        sa.Column("committer_login", sa.String(100), nullable=True),
        sa.Column("seen_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "commit_outcomes",
        sa.Column("sha", sa.String(64), sa.ForeignKey("commit_events.sha"), primary_key=True),
        sa.Column("rule_version", sa.Integer(), nullable=False),
        sa.Column("counts", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("local_day", sa.Date(), nullable=False),
    )
    op.create_index("ix_commit_outcomes_local_day", "commit_outcomes", ["local_day"])
    op.create_table(
        "repository_commits",
        sa.Column("repo_id", sa.Integer(), primary_key=True),
        sa.Column("sha", sa.String(64), sa.ForeignKey("commit_events.sha"), primary_key=True),
    )
    op.create_table(
        "scanned_repositories",
        sa.Column("repo_id", sa.Integer(), primary_key=True),
        sa.Column("full_name", sa.String(200), nullable=False),
    )
    op.create_table(
        "branch_heads",
        sa.Column("repo_id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(255), primary_key=True),
        sa.Column("head_sha", sa.String(64), nullable=False),
    )
    op.create_table(
        "sync_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("last_success_at", sa.DateTime(), nullable=True),
        sa.Column("last_full_scan_at", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("sync_state")
    op.drop_table("branch_heads")
    op.drop_table("scanned_repositories")
    op.drop_table("repository_commits")
    op.drop_index("ix_commit_outcomes_local_day", table_name="commit_outcomes")
    op.drop_table("commit_outcomes")
    op.drop_table("commit_events")
