"""add finished_at to ghazal_views

Revision ID: b5c6d7e8f9a0
Revises: a4b5c6d7e8f9
Create Date: 2026-12-31 00:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b5c6d7e8f9a0'
down_revision: Union[str, Sequence[str], None] = 'a4b5c6d7e8f9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns():
    return {c['name'] for c in sa.inspect(op.get_bind()).get_columns('ghazal_views')}


def upgrade() -> None:
    if 'finished_at' not in _columns():
        op.add_column('ghazal_views', sa.Column('finished_at', sa.DateTime(), nullable=True))
        # آنچه تا امروز «خوانده» شمرده شده، در شمارش تازهٔ سلوک هم می‌ماند
        op.execute("UPDATE ghazal_views SET finished_at = last_viewed_at")


def downgrade() -> None:
    if 'finished_at' in _columns():
        with op.batch_alter_table('ghazal_views') as batch:
            batch.drop_column('finished_at')
