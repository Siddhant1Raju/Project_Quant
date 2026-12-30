"""Scope live_order_reconciliations client_order_id uniqueness to (account_id, client_order_id)."""

from __future__ import annotations

from alembic import op

revision = "0007_scope_reconcile_cid"
down_revision = "0006_scope_fill_trade_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("live_order_reconciliations") as batch_op:
        batch_op.drop_constraint(
            "live_order_reconciliations_client_order_id_key", type_="unique"
        )
        batch_op.create_unique_constraint(
            "uq_live_reconcile_account_cid", ["account_id", "client_order_id"]
        )


def downgrade() -> None:
    with op.batch_alter_table("live_order_reconciliations") as batch_op:
        batch_op.drop_constraint("uq_live_reconcile_account_cid", type_="unique")
        batch_op.create_unique_constraint(
            "live_order_reconciliations_client_order_id_key", ["client_order_id"]
        )
