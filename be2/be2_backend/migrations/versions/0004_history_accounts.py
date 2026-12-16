"""Persist local accounts and protect their dashboard revisions."""
from alembic import op
import sqlalchemy as sa

revision = 'be2_0004'
down_revision = 'be2_0003'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('history_accounts',
                    sa.Column('username', sa.String(64), primary_key=True),
                    sa.Column('salt', sa.LargeBinary(), nullable=False),
                    sa.Column('verifier', sa.LargeBinary(), nullable=False))
    op.create_table('history_sessions',
                    sa.Column('digest', sa.String(64), primary_key=True),
                    sa.Column('username', sa.String(64), sa.ForeignKey('history_accounts.username'), nullable=False),
                    sa.Column('expires_at', sa.Float(), nullable=False))
    with op.batch_alter_table('dashboard_revisions') as table:
        table.add_column(sa.Column('username', sa.String(64), nullable=True))
        table.create_foreign_key('fk_dashboard_account', 'history_accounts', ['username'], ['username'])
        table.create_index('ix_dashboard_user_history', ['username', 'history_id', 'revision'])


def downgrade():
    with op.batch_alter_table('dashboard_revisions') as table:
        table.drop_index('ix_dashboard_user_history')
        table.drop_constraint('fk_dashboard_account', type_='foreignkey')
        table.drop_column('username')
    op.drop_table('history_sessions')
    op.drop_table('history_accounts')
