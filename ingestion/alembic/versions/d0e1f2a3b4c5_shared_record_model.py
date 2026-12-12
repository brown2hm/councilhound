"""shared record model: memberships, vote_casts, item_decisions, projects,
project_links, votes.motion_direction

All derived (councilhound.shared_model.sync rebuilds them); adding them
changes nothing that existing pages read.

Revision ID: d0e1f2a3b4c5
Revises: c9d0e1f2a3b4
"""
import sqlalchemy as sa
from alembic import op

revision = 'd0e1f2a3b4c5'
down_revision = 'c9d0e1f2a3b4'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('votes', sa.Column('motion_direction', sa.String(), nullable=True))

    op.create_table(
        'memberships',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('person_entity_id', sa.Integer(),
                  sa.ForeignKey('entities.id', ondelete='CASCADE'), nullable=False),
        sa.Column('body', sa.String(), nullable=False),
        sa.Column('role', sa.String(), nullable=False),
        sa.Column('district', sa.String()),
        sa.Column('first_seen', sa.Date()),
        sa.Column('last_seen', sa.Date()),
        sa.Column('term_ends', sa.Date()),
        sa.Column('current', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('source', sa.String(), nullable=False),
        sa.UniqueConstraint('person_entity_id', 'body', 'role'),
    )
    op.create_index('ix_memberships_person_entity_id', 'memberships', ['person_entity_id'])

    op.create_table(
        'vote_casts',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('vote_id', sa.Integer(), sa.ForeignKey('votes.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('person_entity_id', sa.Integer(),
                  sa.ForeignKey('entities.id', ondelete='SET NULL')),
        sa.Column('raw_name', sa.Text(), nullable=False),
        sa.Column('cast', sa.String(), nullable=False),
        sa.Column('match', sa.String(), nullable=False),
        sa.UniqueConstraint('vote_id', 'raw_name'),
    )
    op.create_index('ix_vote_casts_vote_id', 'vote_casts', ['vote_id'])
    op.create_index('ix_vote_casts_person_entity_id', 'vote_casts', ['person_entity_id'])

    op.create_table(
        'item_decisions',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('agenda_item_id', sa.Integer(),
                  sa.ForeignKey('agenda_items.id', ondelete='CASCADE'), nullable=False,
                  unique=True),
        sa.Column('meeting_id', sa.Integer(), sa.ForeignKey('meetings.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('outcome', sa.String(), nullable=False),
        sa.Column('deciding_vote_id', sa.Integer(),
                  sa.ForeignKey('votes.id', ondelete='SET NULL')),
        sa.Column('direction', sa.String()),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('source', sa.String(), nullable=False),
        sa.Column('motions', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('meeting_date', sa.Date(), nullable=False),
        sa.Column('rule', sa.Text()),
    )
    op.create_index('ix_item_decisions_meeting_id', 'item_decisions', ['meeting_id'])

    op.create_table(
        'projects',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('slug', sa.String(), nullable=False, unique=True),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('lead_city_project_id', sa.Integer(),
                  sa.ForeignKey('city_projects.id', ondelete='SET NULL'), unique=True),
        sa.Column('status', sa.String()),
        sa.Column('status_source', sa.String()),
        sa.Column('status_date', sa.Date()),
        sa.Column('official_status', sa.String()),
        sa.Column('official_status_date', sa.Date()),
        sa.Column('decision_outcome', sa.String()),
        sa.Column('decision_date', sa.Date()),
        sa.Column('decision_item_id', sa.Integer(),
                  sa.ForeignKey('agenda_items.id', ondelete='SET NULL')),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    op.create_table(
        'project_links',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('project_id', sa.Integer(), sa.ForeignKey('projects.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('city_project_id', sa.Integer(),
                  sa.ForeignKey('city_projects.id', ondelete='CASCADE'), unique=True),
        sa.Column('entity_id', sa.Integer(), sa.ForeignKey('entities.id', ondelete='CASCADE')),
        sa.Column('role', sa.String(), nullable=False),
        sa.UniqueConstraint('project_id', 'entity_id', 'city_project_id'),
    )
    op.create_index('ix_project_links_project_id', 'project_links', ['project_id'])
    op.create_index('ix_project_links_entity_id', 'project_links', ['entity_id'])


def downgrade() -> None:
    op.drop_table('project_links')
    op.drop_table('projects')
    op.drop_table('item_decisions')
    op.drop_table('vote_casts')
    op.drop_table('memberships')
    op.drop_column('votes', 'motion_direction')
