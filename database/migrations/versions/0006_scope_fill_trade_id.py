"""Scope fills exchange_trade_id uniqueness to (account_id, instrument_id, exchange_trade_id)."""

from __future__ import annotations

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
    op.drop_index("uq_fills_exchange_trade", table_name="fills")
    op.execute(
        "CREATE UNIQUE INDEX uq_fills_exchange_trade "
        "ON fills (exchange_trade_id) "
        "WHERE exchange_trade_id IS NOT NULL"
    )
