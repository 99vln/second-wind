"""The ``pushed_at`` last read from each repository (ADR-0005).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("scanned_repositories", sa.Column("pushed_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("scanned_repositories", "pushed_at")
