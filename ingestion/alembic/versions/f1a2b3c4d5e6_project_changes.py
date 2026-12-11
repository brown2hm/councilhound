"""project_page_snapshots + project_changes: what changed on city project pages

Revision ID: f1a2b3c4d5e6
Revises: e8f9a0b1c2d3
Create Date: 2026-12-10 12:00:00.000000

"""
import sqlalchemy as sa
from alembic import op

revision = 'f1a2b3c4d5e6'
down_revision = 'e8f9a0b1c2d3'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'project_page_snapshots',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('city_project_id', sa.Integer(),
                  sa.ForeignKey('city_projects.id', ondelete='CASCADE'),
                  nullable=False, unique=True),
        sa.Column('sections', sa.JSON(), nullable=False),
        sa.Column('content_hash', sa.String(), nullable=False),
        sa.Column('fetched_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_table(
        'project_changes',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('city_project_id', sa.Integer(),
                  sa.ForeignKey('city_projects.id', ondelete='CASCADE'), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('section', sa.Text()),
        sa.Column('headline', sa.Text(), nullable=False),
        sa.Column('summary', sa.Text()),
        sa.Column('before', sa.Text()),
        sa.Column('after', sa.Text()),
        sa.Column('event_date', sa.Date()),
        sa.Column('observed_at', sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column('fingerprint', sa.String(), nullable=False),
        sa.UniqueConstraint('city_project_id', 'fingerprint'),
    )
    op.create_index('ix_project_changes_city_project_id', 'project_changes',
                    ['city_project_id'])


def downgrade() -> None:
    op.drop_index('ix_project_changes_city_project_id', table_name='project_changes')
    op.drop_table('project_changes')
    op.drop_table('project_page_snapshots')
