"""Default backtest_runs.engine to 'nautilus' after Phase 2 legacy engine removal."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_nt_engine_default"
down_revision = "0004_nt_engine"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("backtest_runs") as batch_op:
        batch_op.alter_column(
            "engine",
            existing_type=sa.String(16),
            existing_nullable=False,
            server_default="nautilus",
        )


def downgrade() -> None:
    with op.batch_alter_table("backtest_runs") as batch_op:
        batch_op.alter_column(
            "engine",
            existing_type=sa.String(16),
            existing_nullable=False,
            server_default="legacy",
        )
