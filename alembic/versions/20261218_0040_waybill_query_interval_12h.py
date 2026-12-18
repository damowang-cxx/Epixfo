"""Schedule repeat waybill queries at twelve-hour intervals."""

from alembic import op


revision = "20261218_0040"
down_revision = "20260922_0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("auto_flight_query_settings", "query_interval_hours", server_default="12")
    op.execute("""
        UPDATE auto_flight_query_settings
        SET query_interval_hours = 12, updated_at = NOW()
        WHERE query_interval_hours <> 12
    """)
    op.execute("""
        UPDATE air_waybills
        SET next_query_at = CASE
            WHEN last_query_at < first_monitor_at THEN first_monitor_at
            ELSE last_query_at + INTERVAL '12 hours'
        END
        WHERE monitor_enabled
          AND lifecycle_status NOT IN ('picked_up', 'voided')
          AND first_monitor_at IS NOT NULL
          AND last_query_at IS NOT NULL
          AND next_query_at IS NOT NULL
    """)


def downgrade() -> None:
    op.alter_column("auto_flight_query_settings", "query_interval_hours", server_default="2")
