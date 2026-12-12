"""add score price anchor

Revision ID: a22222222222a
Revises: a22222222222b
Create Date: 2026-12-12 00:00:00.000000

The return windows now anchor to trading dates. Store the anchor date and
the number of valid rows behind each score row so the data-health endpoint
can detect drift.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'a22222222222a'
down_revision: Union[str, Sequence[str], None] = 'a22222222222b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("ticker_scores")}
    with op.batch_alter_table('ticker_scores', schema=None) as batch_op:
        if 'price_asof' not in existing:
            batch_op.add_column(sa.Column('price_asof', sa.Date(), nullable=True))
        if 'frame_rows' not in existing:
            batch_op.add_column(sa.Column('frame_rows', sa.Integer(), nullable=True))


def downgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("ticker_scores")}
    with op.batch_alter_table('ticker_scores', schema=None) as batch_op:
        if 'frame_rows' in existing:
            batch_op.drop_column('frame_rows')
        if 'price_asof' in existing:
            batch_op.drop_column('price_asof')
