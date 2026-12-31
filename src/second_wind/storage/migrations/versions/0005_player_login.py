"""The login the repositories were read with (ADR-0008).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Left empty: nothing says which login the earlier reads used.
    op.add_column("sync_state", sa.Column("player_login", sa.String(39)))


def downgrade() -> None:
    op.drop_column("sync_state", "player_login")
