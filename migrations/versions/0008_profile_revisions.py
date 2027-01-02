"""Track profile edits and independent voice and likeness authorizations."""
from alembic import op
import sqlalchemy as sa

from pipeline.models.entities import ProfileRevision
from pipeline.storage.product_schema import profile_revision_columns

revision = "0008_profile_revisions"
down_revision = "0007_billing_operations"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    for table, additions in profile_revision_columns().items():
        existing = {column["name"] for column in inspector.get_columns(table)}
        for column in additions:
            if column.name not in existing:
                op.add_column(table, column)
    ProfileRevision.__table__.create(conn, checkfirst=True)


def downgrade():
    ProfileRevision.__table__.drop(op.get_bind(), checkfirst=True)
    for table, additions in profile_revision_columns().items():
        with op.batch_alter_table(table) as batch:
            for column in additions:
                batch.drop_column(column.name)
