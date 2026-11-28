"""Create scan jobs and their photo slots."""

import sqlalchemy as sa
from alembic import op

revision = "0003_scan_jobs"
down_revision = "0002_catalog"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "scan_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease", sa.String(36)),
        sa.Column("expires_at", sa.BigInteger()),
        sa.Column("proposal", sa.JSON()),
        sa.Column("error", sa.String(300)),
        sa.CheckConstraint(
            "status IN ('draft', 'queued', 'running', 'ready', 'failed', 'saved')",
            name="valid_scan_status",
        ),
    )
    op.create_index("ix_scan_jobs_created_by", "scan_jobs", ["created_by"])
    op.create_index("ix_scan_jobs_status", "scan_jobs", ["status"])
    op.create_table(
        "scan_photos",
        sa.Column("scan_id", sa.String(36), sa.ForeignKey("scan_jobs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("side", sa.String(20), primary_key=True),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("media_type", sa.String(24), nullable=False),
    )


def downgrade():
    op.drop_table("scan_photos")
    op.drop_table("scan_jobs")
