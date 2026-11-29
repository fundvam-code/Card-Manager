"""Record scans that OpenCode saves automatically in the catalogue."""

import sqlalchemy as sa
from alembic import op

revision = "0006_scan_autosave"
down_revision = "0005_ai_chat"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("scan_jobs", sa.Column("auto_save", sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade():
    op.drop_column("scan_jobs", "auto_save")
