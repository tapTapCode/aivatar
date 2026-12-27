"""Add channel profiles, consent, rights and credit buckets."""

from alembic import op
import sqlalchemy as sa

from pipeline.models.entities import CreditLedger
from pipeline.storage.product_schema import product_columns

revision = "0006_product_foundation"
down_revision = "0005_channel_studio"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    CreditLedger.__table__.metadata.tables["workspace_accounts"].create(conn, checkfirst=True)
    CreditLedger.__table__.create(conn, checkfirst=True)
    inspector = sa.inspect(conn)
    for table, additions in product_columns().items():
        existing = {column["name"] for column in inspector.get_columns(table)}
        for column in additions:
            if column.name not in existing:
                op.add_column(table, column)


def downgrade():
    for table, additions in product_columns().items():
        with op.batch_alter_table(table) as batch:
            for column in additions:
                batch.drop_column(column.name)
