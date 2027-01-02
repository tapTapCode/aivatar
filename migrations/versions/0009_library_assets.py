"""Persist reusable visual assets independently of production attachments."""
from alembic import op

from pipeline.models.entities import LibraryAsset

revision = "0009_library_assets"
down_revision = "0008_profile_revisions"
branch_labels = None
depends_on = None


def upgrade():
    LibraryAsset.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    LibraryAsset.__table__.drop(op.get_bind(), checkfirst=True)
