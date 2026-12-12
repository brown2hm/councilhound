"""votes.source / start_seconds / evidence: votes estimated from a recording

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
"""
import sqlalchemy as sa
from alembic import op

revision = 'c9d0e1f2a3b4'
down_revision = 'b8c9d0e1f2a3'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NULL: from the official record (minutes, actions report, annotated
    # agenda); 'recording': estimated from the meeting's transcript
    op.add_column('votes', sa.Column('source', sa.String(), nullable=True))
    op.add_column('votes', sa.Column('start_seconds', sa.Numeric(), nullable=True))
    op.add_column('votes', sa.Column('evidence', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('votes', 'evidence')
    op.drop_column('votes', 'start_seconds')
    op.drop_column('votes', 'source')
