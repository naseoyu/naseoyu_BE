"""Keep legacy accounts unassigned until the first authenticated choice."""
from alembic import op
import sqlalchemy as sa

revision = 'be2_0005'
down_revision = 'be2_0004'
branch_labels = None
depends_on = None


def upgrade():
    # An inline check allows SQLite to extend the FK parent without rebuilding it.
    op.add_column('history_accounts', sa.Column(
        'account_type', sa.String(8),
        sa.CheckConstraint("account_type IN ('operator', 'tenant')", name='ck_history_account_type'),
        nullable=True))


def downgrade():
    op.drop_column('history_accounts', 'account_type')
