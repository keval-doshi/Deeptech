"""Remove team-invite tokens stored in notification links

Invite notifications used to link to /invite/<token>, which stored a live
access token in plain text. They now point to /dashboard/invitations.

Revision ID: e7a2c4d9f1b6
Revises: d5f1a8b3c2e7
Create Date: 2026-12-08 12:00:00.000000

"""
from alembic import op


# revision identifiers, used by Alembic.
revision = 'e7a2c4d9f1b6'
down_revision = 'd5f1a8b3c2e7'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("UPDATE notifications SET link = '/dashboard/invitations' WHERE link LIKE '/invite/%'")


def downgrade():
    pass  # the tokens are deliberately not restorable
