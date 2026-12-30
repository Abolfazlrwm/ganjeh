"""Reserve a reminder while the messenger request is in flight."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("reminders", sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "reminders", sa.Column("attempts", sa.Integer(), server_default="0", nullable=False)
    )


def downgrade() -> None:
    op.drop_column("reminders", "attempts")
    op.drop_column("reminders", "retry_at")
