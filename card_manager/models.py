from sqlalchemy import JSON, BigInteger, Boolean, CheckConstraint, Column, ForeignKey, Integer, MetaData, String, Table, UniqueConstraint, false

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
    Column("title", String(240)),
    Column("author", String(180)),
    Column("isbn", String(13), index=True),
    Column("publisher", String(180)),
    Column("year", Integer),
    Column("binding", String(80)),
    Column("pages", Integer),
    Column("description", String(700)),
    Column("description_source", JSON),
)

stock_items = Table(
    "stock_items",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("edition_id", ForeignKey("editions.id"), nullable=False, index=True),
    Column("condition", String(240)),
    Column("location", String(160)),
    Column("quantity", Integer),
    Column("version", Integer, nullable=False),
    Column("created_by", ForeignKey("users.id"), nullable=False),
    Column("create_hash", String(64), nullable=False),
    Column("price_research", JSON),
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

ai_chats = Table(
    "ai_chats",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("created_by", ForeignKey("users.id"), nullable=False, index=True),
    Column("created_at", BigInteger, nullable=False),
)

ai_chat_photos = Table(
    "ai_chat_photos",
    metadata,
    Column("chat_id", ForeignKey("ai_chats.id", ondelete="CASCADE"), primary_key=True),
    Column("id", String(36), primary_key=True),
    Column("digest", String(64), nullable=False),
    Column("media_type", String(24), nullable=False),
    Column("created_at", BigInteger, nullable=False),
)

scan_jobs = Table(
    "scan_jobs",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("created_by", ForeignKey("users.id"), nullable=False, index=True),
    Column("created_at", BigInteger, nullable=False),
    Column("status", String(12), nullable=False, index=True),
    Column("attempts", Integer, nullable=False),
    Column("lease", String(36)),
    Column("expires_at", BigInteger),
    Column("proposal", JSON),
    Column("has_damage", Boolean),
    Column("rerun_version", Integer),
    Column("auto_save", Boolean, nullable=False, server_default=false()),
    Column("chat_id", ForeignKey("ai_chats.id"), index=True),
    Column("chat_prompt", String(2000)),
    Column("chat_prices", String(8)),
    Column("error", String(300)),
    CheckConstraint(
        "status IN ('draft', 'queued', 'running', 'ready', 'failed', 'saved')",
        name="valid_scan_status",
    ),
)

scan_photos = Table(
    "scan_photos",
    metadata,
    Column("scan_id", ForeignKey("scan_jobs.id", ondelete="CASCADE"), primary_key=True),
    Column("side", String(20), primary_key=True),
    Column("photo_id", String(36), primary_key=True),
    Column("created_at", BigInteger, nullable=False),
    Column("digest", String(64), nullable=False),
    Column("media_type", String(24), nullable=False),
)
