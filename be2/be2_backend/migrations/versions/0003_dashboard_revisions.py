"""Keep frontend dashboard snapshots independent of worker results."""
from alembic import op
import sqlalchemy as sa

revision = 'be2_0003'
down_revision = 'be2_0002'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'dashboard_revisions',
        sa.Column('history_id', sa.String(36), primary_key=True),
        sa.Column('revision', sa.Integer(), primary_key=True),
        sa.Column('payload', sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table('dashboard_revisions')
