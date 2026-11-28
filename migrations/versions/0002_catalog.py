"""Create book editions, stock items, and photo records."""

import sqlalchemy as sa
from alembic import op

revision = "0002_catalog"
down_revision = "0001_accounts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "editions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("author", sa.String(180)),
        sa.Column("isbn", sa.String(13)),
        sa.Column("publisher", sa.String(180)),
        sa.Column("year", sa.Integer()),
        sa.Column("binding", sa.String(80)),
        sa.Column("pages", sa.Integer()),
    )
    op.create_index("ix_editions_isbn", "editions", ["isbn"])
    op.create_table(
        "stock_items",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("edition_id", sa.String(36), sa.ForeignKey("editions.id"), nullable=False),
        sa.Column("condition", sa.String(240), nullable=False),
        sa.Column("location", sa.String(160), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("create_hash", sa.String(64), nullable=False),
        sa.CheckConstraint("quantity >= 0", name="stock_quantity_nonnegative"),
    )
    op.create_index("ix_stock_items_edition_id", "stock_items", ["edition_id"])
    op.create_table(
        "photos",
        sa.Column("item_id", sa.String(36), sa.ForeignKey("stock_items.id"), primary_key=True),
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("media_type", sa.String(24), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("item_id", "digest", name="unique_photo_per_item"),
    )


def downgrade():
    op.drop_table("photos")
    op.drop_table("stock_items")
    op.drop_table("editions")
