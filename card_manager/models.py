from sqlalchemy import BigInteger, Boolean, CheckConstraint, Column, ForeignKey, Integer, MetaData, String, Table, UniqueConstraint

metadata = MetaData()
ROLES = ("manager", "senior_manager", "admin")
users = Table(
    "users",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("username", String(64), nullable=False, unique=True),
    Column("password_hash", String(128), nullable=False),
    Column("role", String(20), nullable=False),
    Column("active", Boolean, nullable=False),
    CheckConstraint("role IN ('manager', 'senior_manager', 'admin')", name="valid_user_role"),
)
sessions = Table(
    "sessions",
    metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("expires_at", BigInteger, nullable=False, index=True),
)

editions = Table(
    "editions",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("title", String(240), nullable=False),
    Column("author", String(180)),
    Column("isbn", String(13), index=True),
    Column("publisher", String(180)),
    Column("year", Integer),
    Column("binding", String(80)),
    Column("pages", Integer),
)

stock_items = Table(
    "stock_items",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("edition_id", ForeignKey("editions.id"), nullable=False, index=True),
    Column("condition", String(240), nullable=False),
    Column("location", String(160), nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("version", Integer, nullable=False),
    Column("created_by", ForeignKey("users.id"), nullable=False),
    Column("create_hash", String(64), nullable=False),
    CheckConstraint("quantity >= 0", name="stock_quantity_nonnegative"),
)

photos = Table(
    "photos",
    metadata,
    Column("item_id", ForeignKey("stock_items.id"), primary_key=True),
    Column("id", String(36), primary_key=True),
    Column("digest", String(64), nullable=False),
    Column("media_type", String(24), nullable=False),
    Column("created_at", BigInteger, nullable=False),
    UniqueConstraint("item_id", "digest", name="unique_photo_per_item"),
)
