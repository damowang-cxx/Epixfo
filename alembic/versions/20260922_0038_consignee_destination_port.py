"""Assign destination ports to consignee contacts."""

from app.core.platform_patch import patch_platform_wmi

patch_platform_wmi()

from alembic import op
import sqlalchemy as sa

revision = "20260922_0038"
down_revision = "20260919_0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "consignee_contacts",
        sa.Column("destination_port", sa.String(16), sa.ForeignKey("destination_ports.code"), nullable=True),
    )
    op.create_index("idx_consignee_contacts_destination_port", "consignee_contacts", ["destination_port"])


def downgrade() -> None:
    op.drop_index("idx_consignee_contacts_destination_port", table_name="consignee_contacts")
    op.drop_column("consignee_contacts", "destination_port")
