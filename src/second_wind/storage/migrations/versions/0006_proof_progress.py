"""The proof time of each repository, and when it was last tried while in doubt (ADR-0010).

Revision ID: 0006
Revises: 0005
Create Date: 2027-01-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Left empty: no earlier read says it was part of a proof, and no wait is running.
    op.add_column("known_repositories", sa.Column("proved_at", sa.DateTime()))
    op.add_column("known_repositories", sa.Column("retried_at", sa.DateTime()))


def downgrade() -> None:
    op.drop_column("known_repositories", "retried_at")
    op.drop_column("known_repositories", "proved_at")
