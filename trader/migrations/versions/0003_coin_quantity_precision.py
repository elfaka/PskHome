"""coin quantity precision (8 decimals)

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-01

Upbit KRW market quantities have up to 8 decimals (e.g. 0.00012345 BTC).
DECIMAL(20,6) silently rounds them, which breaks FILLED checks and recovery consistency checks.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = (
    ("positions", "qty"),
    ("orders", "qty"),
    ("orders", "filled_qty"),
    ("fills", "qty"),
    ("quotes", "volume"),
    ("bars", "volume"),
)


def upgrade() -> None:
    for table, column in COLUMNS:
        op.alter_column(
            table,
            column,
            existing_type=sa.Numeric(precision=20, scale=6),
            type_=sa.Numeric(precision=28, scale=8),
            existing_nullable=False,
        )


def downgrade() -> None:
    for table, column in COLUMNS:
        op.alter_column(
            table,
            column,
            existing_type=sa.Numeric(precision=28, scale=8),
            type_=sa.Numeric(precision=20, scale=6),
            existing_nullable=False,
        )
