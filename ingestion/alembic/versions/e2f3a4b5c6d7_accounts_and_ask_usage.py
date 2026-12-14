"""accounts (users, user_sessions, login_tokens) and ask_usage

New tables only; nothing existing changes.

Revision ID: e2f3a4b5c6d7
Revises: d0e1f2a3b4c5
"""
import sqlalchemy as sa
from alembic import op

revision = 'e2f3a4b5c6d7'
down_revision = 'd0e1f2a3b4c5'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'users',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('email', sa.Text(), nullable=False, unique=True),
        sa.Column('google_sub', sa.String(), unique=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column('last_login_at', sa.DateTime(timezone=True)),
        sa.Column('area_lat', sa.Numeric()),
        sa.Column('area_lng', sa.Numeric()),
        sa.Column('area_label', sa.Text()),
        sa.Column('district', sa.String()),
        sa.Column('interests', sa.JSON(), nullable=False, server_default='[]'),
    )
    op.create_table(
        'user_sessions',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('token_hash', sa.String(), nullable=False, unique=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_seen_at', sa.DateTime(timezone=True)),
    )
    op.create_index('ix_user_sessions_user_id', 'user_sessions', ['user_id'])
    op.create_table(
        'login_tokens',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('email', sa.Text(), nullable=False),
        sa.Column('token_hash', sa.String(), nullable=False, unique=True),
        sa.Column('next_path', sa.Text()),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True)),
    )
    op.create_index('ix_login_tokens_email', 'login_tokens', ['email'])
    op.create_table(
        'ask_usage',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('asked_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('visitor', sa.String(), nullable=False),
        sa.Column('status', sa.String(), nullable=False, server_default='started'),
        sa.Column('input_tokens', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('output_tokens', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('cache_read_tokens', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('cache_write_tokens', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('web_searches', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('cost_usd', sa.Numeric(10, 5), nullable=False, server_default='0'),
    )
    op.create_index('ix_ask_usage_asked_at', 'ask_usage', ['asked_at'])
    op.create_index('ix_ask_usage_user_id', 'ask_usage', ['user_id'])
    op.create_index('ix_ask_usage_visitor', 'ask_usage', ['visitor'])


def downgrade() -> None:
    op.drop_table('ask_usage')
    op.drop_table('login_tokens')
    op.drop_table('user_sessions')
    op.drop_table('users')
