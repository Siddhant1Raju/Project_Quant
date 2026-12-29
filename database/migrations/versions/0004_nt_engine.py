"""Phase 1 NautilusTrader engine flag, idempotency indexes, and live_strategy_runs."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_nt_engine"
down_revision = "0003_phase6_futures_risk_live"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "backtest_runs",
        sa.Column("engine", sa.String(16), nullable=False, server_default="legacy"),
    )

    op.execute(
        "CREATE UNIQUE INDEX uq_orders_account_client_order "
        "ON orders (account_id, client_order_id) WHERE client_order_id IS NOT NULL"
    )
    op.add_column("fills", sa.Column("exchange_trade_id", sa.String(64), nullable=True))
    op.execute(
        "CREATE UNIQUE INDEX uq_fills_exchange_trade "
        "ON fills (exchange_trade_id) WHERE exchange_trade_id IS NOT NULL"
    )

    op.create_table(
        "live_strategy_runs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "account_id",
            sa.String(64),
            sa.ForeignKey("accounts.id"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "script_id",
            sa.String(64),
            sa.ForeignKey("python_scripts.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("strategy_class", sa.String(128), nullable=False),
        sa.Column("venue", sa.String(32), nullable=False),
        sa.Column("venue_symbol", sa.String(32), nullable=False),
        sa.Column("params_json", sa.JSON, nullable=False, server_default="{}"),
        sa.Column(
            "status",
            sa.String(16),
            nullable=False,
            index=True,
            server_default="starting",
        ),
        sa.Column("node_instance_id", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )


def downgrade() -> None:
    op.drop_table("live_strategy_runs")
    op.drop_index("uq_fills_exchange_trade", table_name="fills")
    op.drop_column("fills", "exchange_trade_id")
    op.drop_index("uq_orders_account_client_order", table_name="orders")
    op.drop_column("backtest_runs", "engine")
