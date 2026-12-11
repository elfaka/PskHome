"""book snapshots

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-11 15:30:00

1분봉마다 호가 요약(최우선 호가, 1·5·10호가 누적 잔량)을 남기는 book_snapshots. 측정·학습 데이터용이다.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _amount() -> sa.Numeric:  # type: ignore[type-arg]
    return sa.Numeric(precision=20, scale=4)


def _qty() -> sa.Numeric:  # type: ignore[type-arg]
    return sa.Numeric(precision=20, scale=6)


def upgrade() -> None:
    op.create_table(
        "book_snapshots",
        sa.Column("symbol", sa.String(length=16), nullable=False),
        sa.Column("interval_s", sa.Integer(), nullable=False),
        sa.Column("bar_ts", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("received_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("book_ts", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("bid1", _amount(), nullable=True),
        sa.Column("ask1", _amount(), nullable=True),
        sa.Column("bid1_qty", _qty(), nullable=True),
        sa.Column("ask1_qty", _qty(), nullable=True),
        sa.Column("bid5_qty", _qty(), nullable=True),
        sa.Column("ask5_qty", _qty(), nullable=True),
        sa.Column("bid10_qty", _qty(), nullable=True),
        sa.Column("ask10_qty", _qty(), nullable=True),
        sa.PrimaryKeyConstraint("symbol", "interval_s", "bar_ts", name=op.f("pk_book_snapshots")),
    )


def downgrade() -> None:
    op.drop_table("book_snapshots")
