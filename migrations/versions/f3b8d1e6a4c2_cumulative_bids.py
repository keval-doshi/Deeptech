"""bids.charge_paise: cumulative bids, where raising a bid costs only the difference

Every bid placed before this change was paid in full, so its charge equals its
amount. The live ranking is unchanged by this migration.

Revision ID: f3b8d1e6a4c2
Revises: e7a2c4d9f1b6
Create Date: 2026-12-09 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f3b8d1e6a4c2'
down_revision = 'e7a2c4d9f1b6'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('bids', schema=None) as batch_op:
        batch_op.add_column(sa.Column('charge_paise', sa.BigInteger(), nullable=True))
    op.execute("UPDATE bids SET charge_paise = amount_paise")
    with op.batch_alter_table('bids', schema=None) as batch_op:
        batch_op.alter_column('charge_paise', existing_type=sa.BigInteger(), nullable=False)
        batch_op.create_check_constraint(op.f('ck_bids_charge_positive'), 'charge_paise > 0')


def downgrade():
    with op.batch_alter_table('bids', schema=None) as batch_op:
        batch_op.drop_constraint(op.f('ck_bids_charge_positive'), type_='check')
        batch_op.drop_column('charge_paise')
