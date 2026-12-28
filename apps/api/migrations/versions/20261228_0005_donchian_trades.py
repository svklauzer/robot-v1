"""add donchian_trades table (one row per closed Donchian trade)

Revision ID: 20261228_0005
Revises: 20260902_0004
Create Date: 2026-12-28 00:05:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261228_0005"
down_revision = "20260902_0004"
branch_labels = None
depends_on = None


def _has_table(table_name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table_name)


def upgrade() -> None:
    if not _has_table("donchian_trades"):
        op.create_table(
            "donchian_trades",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("tf", sa.String(length=8), nullable=False),
            sa.Column("symbol", sa.String(length=40), nullable=False),
            sa.Column("side", sa.String(length=8), nullable=False),
            sa.Column("mode", sa.String(length=12), nullable=False),
            sa.Column("reason", sa.String(length=40), nullable=True),
            sa.Column("opened_at", sa.String(length=40), nullable=True),
            sa.Column("closed_at", sa.String(length=40), nullable=False),
            sa.Column("r", sa.Float(), nullable=True),
            sa.Column("pnl_usdt", sa.Float(), nullable=True),
            sa.Column("record", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        )
        op.create_index("ix_donchian_trades_tf", "donchian_trades", ["tf"])
        op.create_index("ix_donchian_trades_symbol", "donchian_trades", ["symbol"])
        op.create_index("ix_donchian_trades_mode", "donchian_trades", ["mode"])
        op.create_index("ix_donchian_trades_closed_at", "donchian_trades", ["closed_at"])


def downgrade() -> None:
    if _has_table("donchian_trades"):
        op.drop_table("donchian_trades")
