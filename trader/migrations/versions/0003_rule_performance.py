"""rule performance levels

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-09 18:30:00

signal_performance 에 "규칙대로 거래했다면"(horizon = rule) 평가용 열을 더한다. 모두 NULL 허용이라 기존 행은 그대로다.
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
    ("stop_price", sa.Numeric(precision=20, scale=4)),
    ("take_price", sa.Numeric(precision=20, scale=4)),
    ("cost_buy_rate", sa.Numeric(precision=12, scale=8)),
    ("cost_sell_rate", sa.Numeric(precision=12, scale=8)),
    ("slippage_rate", sa.Numeric(precision=12, scale=8)),
)


def upgrade() -> None:
    for name, type_ in COLUMNS:
        op.add_column("signal_performance", sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    for name, _ in reversed(COLUMNS):
        op.drop_column("signal_performance", name)
