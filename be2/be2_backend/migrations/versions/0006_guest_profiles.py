"""Short-lived analysis profiles with no account or history privileges."""
from alembic import op
import sqlalchemy as sa

revision = 'be2_0006'
down_revision = 'be2_0005'
branch_labels = depends_on = None


def upgrade():
    op.create_table('guest_profiles',
        sa.Column('digest', sa.String(64), primary_key=True),
        sa.Column('account_type', sa.String(8), nullable=False),
        sa.Column('expires_at', sa.Float(), nullable=False),
        sa.CheckConstraint("account_type IN ('operator', 'tenant')", name='ck_guest_type'))
    op.create_index('ix_guest_expiry', 'guest_profiles', ['expires_at'])


def downgrade():
    op.drop_table('guest_profiles')
