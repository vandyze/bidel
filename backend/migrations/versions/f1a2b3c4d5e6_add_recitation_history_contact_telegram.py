"""add recitation, history visits, contact messages and telegram auth

Revision ID: f1a2b3c4d5e6
Revises: e3a4b5c6d7e8
Create Date: 2026-12-02 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f1a2b3c4d5e6'
down_revision: Union[str, Sequence[str], None] = 'e3a4b5c6d7e8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    # ── users.password_set ──────────────────────────────────────────────
    user_cols = {c['name'] for c in insp.get_columns('users')}
    if 'password_set' not in user_cols:
        with op.batch_alter_table('users') as batch:
            batch.add_column(sa.Column(
                'password_set', sa.Boolean(), nullable=False,
                server_default=sa.text('true'),
            ))

    # ── ghazal_audio ────────────────────────────────────────────────────
    if 'ghazal_audio' not in tables:
        op.create_table(
            'ghazal_audio',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('ghazal_number', sa.Integer(),
                      sa.ForeignKey('ghazals.number'), nullable=False, unique=True),
            sa.Column('duration', sa.Float(), nullable=False),
            sa.Column('beyts', sa.JSON(), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=True),
        )
        op.create_index('ix_ghazal_audio_ghazal_number', 'ghazal_audio', ['ghazal_number'])

    # ── ghazal_visits ───────────────────────────────────────────────────
    if 'ghazal_visits' not in tables:
        op.create_table(
            'ghazal_visits',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('ghazal_id', sa.Integer(), sa.ForeignKey('ghazals.id'), nullable=False),
            sa.Column('visited_at', sa.DateTime(), nullable=True),
        )
        op.create_index('ix_ghazal_visits_user_id', 'ghazal_visits', ['user_id'])
        op.create_index('ix_ghazal_visits_ghazal_id', 'ghazal_visits', ['ghazal_id'])
        op.create_index('ix_ghazal_visits_visited_at', 'ghazal_visits', ['visited_at'])

    # ── contact_messages ────────────────────────────────────────────────
    if 'contact_messages' not in tables:
        op.create_table(
            'contact_messages',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
            sa.Column('name', sa.String(), nullable=True),
            sa.Column('contact', sa.String(), nullable=True),
            sa.Column('subject', sa.String(), nullable=False),
            sa.Column('message', sa.Text(), nullable=False),
            sa.Column('poem_type', sa.String(), nullable=True),
            sa.Column('poem_id', sa.Integer(), nullable=True),
            sa.Column('couplet_index', sa.Integer(), nullable=True),
            sa.Column('status', sa.String(), nullable=False, server_default='new'),
            sa.Column('created_at', sa.DateTime(), nullable=True),
        )
        op.create_index('ix_contact_messages_user_id', 'contact_messages', ['user_id'])
        op.create_index('ix_contact_messages_created_at', 'contact_messages', ['created_at'])

    # ── telegram_login_requests ─────────────────────────────────────────
    if 'telegram_login_requests' not in tables:
        op.create_table(
            'telegram_login_requests',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('state', sa.String(), nullable=False, unique=True),
            sa.Column('verifier', sa.String(), nullable=False),
            sa.Column('nonce', sa.String(), nullable=False),
            sa.Column('purpose', sa.String(), nullable=False),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
            sa.Column('ip', sa.String(), nullable=True),
            sa.Column('user_agent', sa.String(), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('expires_at', sa.DateTime(), nullable=False),
            sa.Column('consumed_at', sa.DateTime(), nullable=True),
        )
        op.create_index('ix_telegram_login_requests_state', 'telegram_login_requests', ['state'])

    # ── telegram_login_codes ────────────────────────────────────────────
    if 'telegram_login_codes' not in tables:
        op.create_table(
            'telegram_login_codes',
            sa.Column('code', sa.String(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('expires_at', sa.DateTime(), nullable=False),
            sa.Column('used_at', sa.DateTime(), nullable=True),
        )

    # ── telegram_accounts ───────────────────────────────────────────────
    if 'telegram_accounts' not in tables:
        op.create_table(
            'telegram_accounts',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False, unique=True),
            sa.Column('telegram_id', sa.String(), nullable=False, unique=True),
            sa.Column('sub', sa.String(), nullable=True),
            sa.Column('username', sa.String(), nullable=True),
            sa.Column('phone', sa.String(), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
        )
        op.create_index('ix_telegram_accounts_user_id', 'telegram_accounts', ['user_id'])
        op.create_index('ix_telegram_accounts_telegram_id', 'telegram_accounts', ['telegram_id'])


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    for name in ('telegram_accounts', 'telegram_login_codes',
                 'telegram_login_requests', 'contact_messages',
                 'ghazal_visits', 'ghazal_audio'):
        if name in tables:
            op.drop_table(name)

    user_cols = {c['name'] for c in insp.get_columns('users')}
    if 'password_set' in user_cols:
        with op.batch_alter_table('users') as batch:
            batch.drop_column('password_set')
