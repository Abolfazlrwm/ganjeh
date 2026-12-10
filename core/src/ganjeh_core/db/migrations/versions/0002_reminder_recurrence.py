"""Store optional recurrence rules for reminders."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("reminders", sa.Column("recurrence", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("reminders", "recurrence")
