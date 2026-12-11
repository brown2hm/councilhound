"""city_projects.path: the line a road or trail project follows

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
Create Date: 2026-12-11 14:00:00.000000

"""
import sqlalchemy as sa
from alembic import op

revision = 'b8c9d0e1f2a3'
down_revision = 'a7b8c9d0e1f2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('city_projects', sa.Column('path', sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column('city_projects', 'path')
