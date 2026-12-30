"""add mohit azam

Revision ID: a4b5c6d7e8f9
Revises: f1a2b3c4d5e6
Create Date: 2026-12-31 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a4b5c6d7e8f9'
down_revision: Union[str, Sequence[str], None] = 'f1a2b3c4d5e6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if 'mohit_azam' not in sa.inspect(bind).get_table_names():
        op.create_table(
            'mohit_azam',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('number', sa.Integer(), nullable=False),
            sa.Column('title', sa.String(), nullable=False),
            sa.Column('part', sa.String(), nullable=True),
            sa.Column('type', sa.String(), nullable=False),
            sa.Column('couplets', sa.JSON(), nullable=True),
            sa.Column('content', sa.Text(), nullable=True),
            sa.Column('note', sa.Text(), nullable=True),
        )

    indexes = {i['name'] for i in sa.inspect(bind).get_indexes('mohit_azam')}
    if 'ix_mohit_azam_id' not in indexes:
        op.create_index('ix_mohit_azam_id', 'mohit_azam', ['id'])
    if 'ix_mohit_azam_number' not in indexes:
        op.create_index('ix_mohit_azam_number', 'mohit_azam', ['number'], unique=True)


def downgrade() -> None:
    if 'mohit_azam' in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table('mohit_azam')
