"""Mark existing airline-file waybills as customs data uploaded."""

from app.core.platform_patch import patch_platform_wmi

patch_platform_wmi()

from alembic import op

revision = "20260922_0039"
down_revision = "20260922_0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        UPDATE air_waybills AS w
        SET customs_data_uploaded_at = f.uploaded_at,
            customs_data_uploaded_by = f.uploaded_by
        FROM waybill_airline_files AS f
        WHERE f.waybill_id = w.id
          AND w.customs_data_uploaded_at IS NULL
    """)
    op.execute("""
        UPDATE waybill_alerts AS a
        SET status = 'resolved', resolved_at = NOW()
        WHERE a.alert_type = 'customs_data_not_uploaded_after_departure'
          AND a.status = 'active'
          AND EXISTS (
              SELECT 1 FROM waybill_airline_files AS f WHERE f.waybill_id = a.waybill_id
          )
    """)
    op.execute("""
        UPDATE air_waybills AS w
        SET alert_level = (
            SELECT a.alert_level
            FROM waybill_alerts AS a
            WHERE a.waybill_id = w.id AND a.status = 'active'
            ORDER BY CASE a.alert_level
                WHEN 'critical' THEN 3 WHEN 'warning' THEN 2 ELSE 1
            END DESC
            LIMIT 1
        )
        WHERE EXISTS (SELECT 1 FROM waybill_airline_files AS f WHERE f.waybill_id = w.id)
    """)


def downgrade() -> None:
    # The original manual confirmations cannot be distinguished after backfill.
    pass
