"""Scope fills exchange_trade_id uniqueness to (account_id, instrument_id, exchange_trade_id)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_scope_fill_trade_id"
down_revision = "0005_nt_engine_default"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("uq_fills_exchange_trade", table_name="fills")
    op.execute(
        "CREATE UNIQUE INDEX uq_fills_exchange_trade "
        "ON fills (account_id, instrument_id, exchange_trade_id) "
        "WHERE exchange_trade_id IS NOT NULL"
    )


def downgrade() -> None:
    conn = op.get_bind()
    dups = conn.execute(
        sa.text(
            "SELECT COUNT(*) FROM ("
            "  SELECT exchange_trade_id FROM fills "
            "  WHERE exchange_trade_id IS NOT NULL "
            "  GROUP BY exchange_trade_id HAVING COUNT(*) > 1"
            ") d"
        )
    ).scalar_one()
    if dups:
        raise RuntimeError(
            f"Cannot downgrade 0006_scope_fill_trade_id: {dups} duplicate exchange_trade_id(s) "
            "exist across instruments/accounts"
        )
    op.drop_index("uq_fills_exchange_trade", table_name="fills")
    op.execute(
        "CREATE UNIQUE INDEX uq_fills_exchange_trade "
        "ON fills (exchange_trade_id) "
        "WHERE exchange_trade_id IS NOT NULL"
    )
