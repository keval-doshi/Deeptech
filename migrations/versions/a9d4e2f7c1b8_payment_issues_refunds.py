"""payment_issues: refund requests and payment problems, resolved by an admin

Adds the 'refunded' status to payments and bids.

Revision ID: a9d4e2f7c1b8
Revises: f3b8d1e6a4c2
Create Date: 2026-12-09 18:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a9d4e2f7c1b8'
down_revision = 'f3b8d1e6a4c2'
branch_labels = None
depends_on = None

PAYMENT_OLD = "status IN ('created', 'paid', 'failed', 'cancelled', 'expired')"
PAYMENT_NEW = "status IN ('created', 'paid', 'failed', 'cancelled', 'expired', 'refunded')"
BID_OLD = "status IN ('pending_payment', 'active', 'superseded', 'expired', 'cancelled', 'failed')"
BID_NEW = "status IN ('pending_payment', 'active', 'superseded', 'expired', 'cancelled', 'failed', 'refunded')"


def _swap_status_check(table, condition):
    with op.batch_alter_table(table, schema=None) as batch_op:
        batch_op.drop_constraint(op.f(f'ck_{table}_status_valid'), type_='check')
        batch_op.create_check_constraint(op.f(f'ck_{table}_status_valid'), condition)


def upgrade():
    _swap_status_check('payments', PAYMENT_NEW)
    _swap_status_check('bids', BID_NEW)
    op.create_table(
        'payment_issues',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('payment_id', sa.Integer(), nullable=False),
        sa.Column('startup_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('amount_paise', sa.BigInteger(), nullable=False),
        sa.Column('total_before_paise', sa.BigInteger(), nullable=True),
        sa.Column('total_after_paise', sa.BigInteger(), nullable=True),
        sa.Column('provider_payment_id', sa.String(length=64), nullable=True),
        sa.Column('note', sa.String(length=1000), nullable=False),
        sa.Column('screenshot_path', sa.String(length=255), nullable=True),
        sa.Column('screenshot_name', sa.String(length=120), nullable=True),
        sa.Column('refund_reference', sa.String(length=64), nullable=True),
        sa.Column('resolution_note', sa.String(length=500), nullable=True),
        sa.Column('resolved_by_id', sa.Integer(), nullable=True),
        sa.Column('resolved_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("kind IN ('refund_request', 'failed_debit', 'amount_mismatch')",
                           name=op.f('ck_payment_issues_kind_valid')),
        sa.CheckConstraint("status IN ('open', 'refunded', 'applied', 'closed')",
                           name=op.f('ck_payment_issues_status_valid')),
        sa.ForeignKeyConstraint(['payment_id'], ['payments.id'], name=op.f('fk_payment_issues_payment_id_payments'),
                                ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['startup_id'], ['startups.id'], name=op.f('fk_payment_issues_startup_id_startups'),
                                ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_payment_issues_user_id_users'),
                                ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['resolved_by_id'], ['users.id'], name=op.f('fk_payment_issues_resolved_by_id_users'),
                                ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_payment_issues')),
        sa.UniqueConstraint('payment_id', 'kind', name='uq_payment_issues_payment_kind'),
    )
    with op.batch_alter_table('payment_issues', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_payment_issues_created_at'), ['created_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_payment_issues_payment_id'), ['payment_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_payment_issues_startup_id'), ['startup_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_payment_issues_status'), ['status'], unique=False)


def downgrade():
    op.drop_table('payment_issues')
    op.execute("UPDATE bids SET status = 'expired' WHERE status = 'refunded'")
    op.execute("UPDATE payments SET status = 'paid' WHERE status = 'refunded'")
    _swap_status_check('bids', BID_OLD)
    _swap_status_check('payments', PAYMENT_OLD)
