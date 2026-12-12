"""city_projects.short_title: a plain-English title for a case-numbered project

Revision ID: a7b8c9d0e1f2
Revises: f1a2b3c4d5e6
Create Date: 2026-12-11 12:00:00.000000

"""
import sqlalchemy as sa
from alembic import op

revision = 'a7b8c9d0e1f2'
down_revision = 'f1a2b3c4d5e6'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('city_projects', sa.Column('short_title', sa.Text(), nullable=True))
    # a hash of what the title was written from: a changed description rewrites it
    op.add_column('city_projects', sa.Column('short_title_key', sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column('city_projects', 'short_title_key')
    op.drop_column('city_projects', 'short_title')
