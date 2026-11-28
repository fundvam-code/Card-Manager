"""Add private AI conversations and their worker jobs."""

import sqlalchemy as sa
from alembic import op

revision = "0005_ai_chat"
down_revision = "0004_scan_details"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ai_chats",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_ai_chats_created_by", "ai_chats", ["created_by"])
    op.create_table(
        "ai_chat_photos",
        sa.Column("chat_id", sa.String(36), sa.ForeignKey("ai_chats.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("media_type", sa.String(24), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
    )
    op.add_column("scan_jobs", sa.Column("chat_id", sa.String(36)))
    op.create_foreign_key("fk_scan_jobs_chat", "scan_jobs", "ai_chats", ["chat_id"], ["id"])
    op.create_index("ix_scan_jobs_chat_id", "scan_jobs", ["chat_id"])
    op.add_column("scan_jobs", sa.Column("chat_prompt", sa.String(2000)))
    op.add_column("scan_jobs", sa.Column("chat_prices", sa.String(8)))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM ai_chats)")):
        raise RuntimeError("Export AI conversations before downgrading")
    op.drop_column("scan_jobs", "chat_prices")
    op.drop_column("scan_jobs", "chat_prompt")
    op.drop_index("ix_scan_jobs_chat_id", table_name="scan_jobs")
    op.drop_constraint("fk_scan_jobs_chat", "scan_jobs", type_="foreignkey")
    op.drop_column("scan_jobs", "chat_id")
    op.drop_table("ai_chat_photos")
    op.drop_table("ai_chats")
