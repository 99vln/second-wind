"""The current egg or dragon (ADR-0007).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "current_dragon",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("egg_laid_at", sa.DateTime(), nullable=False),
        sa.Column("name", sa.String(20), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_current_dragon_single_row"),
    )


def downgrade() -> None:
    op.drop_table("current_dragon")
