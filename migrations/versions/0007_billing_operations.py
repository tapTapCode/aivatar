"""Persist billing idempotency keys with credit movements."""

from alembic import op
from pipeline.models.entities import BillingOperation

revision = "0007_billing_operations"
down_revision = "0006_product_foundation"
branch_labels = None
depends_on = None


def upgrade():
    BillingOperation.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    BillingOperation.__table__.drop(op.get_bind(), checkfirst=True)
