"""Preserve existing scans and allow multiple damage photos and price evidence."""

import sqlalchemy as sa
from alembic import op

revision = "0004_scan_details"
down_revision = "0003_scan_jobs"
branch_labels = None
depends_on = None

PRIMARY_PHOTO = "00000000-0000-0000-0000-000000000000"


def upgrade():
    op.alter_column("editions", "title", nullable=True)
    for name in ("condition", "location", "quantity"):
        op.alter_column("stock_items", name, nullable=True)
    op.add_column("editions", sa.Column("description", sa.String(700)))
    op.add_column("editions", sa.Column("description_source", sa.JSON()))
    op.add_column("stock_items", sa.Column("price_research", sa.JSON()))
    op.add_column("scan_jobs", sa.Column("has_damage", sa.Boolean()))
    op.add_column("scan_jobs", sa.Column("rerun_version", sa.Integer()))
    op.add_column("scan_photos", sa.Column("photo_id", sa.String(36), nullable=False, server_default=PRIMARY_PHOTO))
    op.add_column("scan_photos", sa.Column("created_at", sa.BigInteger(), nullable=False, server_default=sa.text("0")))
    op.drop_constraint("scan_photos_pkey", "scan_photos", type_="primary")
    op.create_primary_key("scan_photos_pkey", "scan_photos", ["scan_id", "side", "photo_id"])
    op.alter_column("scan_photos", "photo_id", server_default=None)
    op.alter_column("scan_photos", "created_at", server_default=None)


def downgrade():
    with_data = op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM editions WHERE title IS NULL OR description IS NOT NULL OR description_source IS NOT NULL "
        "UNION ALL SELECT 1 FROM stock_items WHERE price_research IS NOT NULL OR condition IS NULL OR location IS NULL OR quantity IS NULL "
        "UNION ALL SELECT 1 FROM scan_jobs WHERE has_damage IS NOT NULL OR rerun_version IS NOT NULL "
        "UNION ALL SELECT 1 FROM scan_photos WHERE photo_id != :primary_photo)"
    ).bindparams(primary_photo=PRIMARY_PHOTO))
    if with_data:
        raise RuntimeError("Export scan details added by this migration before downgrading")
    op.drop_constraint("scan_photos_pkey", "scan_photos", type_="primary")
    op.create_primary_key("scan_photos_pkey", "scan_photos", ["scan_id", "side"])
    op.drop_column("scan_photos", "created_at")
    op.drop_column("scan_photos", "photo_id")
    op.drop_column("scan_jobs", "rerun_version")
    op.drop_column("scan_jobs", "has_damage")
    op.drop_column("stock_items", "price_research")
    op.drop_column("editions", "description_source")
    op.drop_column("editions", "description")
    for name in ("condition", "location", "quantity"):
        op.alter_column("stock_items", name, nullable=False)
    op.alter_column("editions", "title", nullable=False)
