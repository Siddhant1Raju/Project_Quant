"""Scope live_order_reconciliations client_order_id uniqueness to (account_id, client_order_id)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007_scope_reconcile_cid"
down_revision = "0006_scope_fill_trade_id"
branch_labels = None
depends_on = None


def _drop_cid_unique(batch_op: op.BatchOperations, table: str, cols: list[str]) -> None:  # type: ignore[name-defined]
    insp = sa.inspect(op.get_bind())
    for uq in insp.get_unique_constraints(table):
        if list(uq.get("column_names") or []) == cols and uq.get("name"):
            batch_op.drop_constraint(str(uq["name"]), type_="unique")
            return


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        # SQLite unnamed inline UNIQUE column constraints are replaced via explicit table copy.
        with op.batch_alter_table(
            "live_order_reconciliations", recreate="always"
        ) as batch_op:
            _drop_cid_unique(
                batch_op, "live_order_reconciliations", ["client_order_id"]
            )
            batch_op.create_unique_constraint(
                "uq_live_reconcile_account_cid", ["account_id", "client_order_id"]
            )
    else:
        op.drop_constraint(
            "live_order_reconciliations_client_order_id_key",
            "live_order_reconciliations",
            type_="unique",
        )
        op.create_unique_constraint(
            "uq_live_reconcile_account_cid",
            "live_order_reconciliations",
            ["account_id", "client_order_id"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table(
            "live_order_reconciliations", recreate="always"
        ) as batch_op:
            _drop_cid_unique(
                batch_op,
                "live_order_reconciliations",
                ["account_id", "client_order_id"],
            )
            batch_op.create_unique_constraint(
                "live_order_reconciliations_client_order_id_key", ["client_order_id"]
            )
    else:
        op.drop_constraint(
            "uq_live_reconcile_account_cid",
            "live_order_reconciliations",
            type_="unique",
        )
        op.create_unique_constraint(
            "live_order_reconciliations_client_order_id_key",
            "live_order_reconciliations",
            ["client_order_id"],
        )
