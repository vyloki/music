"""
Wave - MongoDB Async Database Connection
Uses Motor (async MongoDB driver) with connection pooling.
"""

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from app.config import settings
import logging
import certifi

logger = logging.getLogger(__name__)


class Database:
    """MongoDB async database manager with connection pooling."""

    client: AsyncIOMotorClient = None
    db: AsyncIOMotorDatabase = None

    async def connect(self) -> None:
        """Establish connection to MongoDB Atlas."""
        try:
            ca_file = certifi.where()
            self.client = AsyncIOMotorClient(
                settings.mongodb_uri,
                maxPoolSize=max(10, int(settings.mongodb_max_pool_size)),
                minPoolSize=max(1, int(settings.mongodb_min_pool_size)),
                serverSelectionTimeoutMS=5000,
                connectTimeoutMS=10000,
                tlsCAFile=ca_file,
            )
            self.db = self.client[settings.mongodb_db_name]

            # Verify connection by pinging the server
            await self.client.admin.command("ping")
            logger.info(
                f"✅ Connected to MongoDB Atlas — "
                f"Database: {settings.mongodb_db_name}"
            )

            # Create indexes for performance
            await self._create_indexes()

        except Exception as e:
            logger.error(f"❌ Failed to connect to MongoDB: {e}")
            raise

    async def _create_indexes(self) -> None:
        """Create database indexes with per-index isolation and TTL expiration."""
        index_definitions = [
            # Users collection
            ("users", "email", {"unique": True}),
            ("users", "username", {"unique": True}),
            ("users", "pair_code", {"unique": True, "sparse": True}),

            # Pair requests & notifications
            ("pair_requests", [("to_user_id", 1), ("status", 1), ("created_at", -1)], {}),
            ("pair_requests", [("from_user_id", 1), ("to_user_id", 1)], {}),

            # Playlists collection
            ("playlists", "user_id", {}),

            # Listening history
            ("listening_history", [("user_id", 1), ("played_at", -1)], {}),
            ("listening_history", [("user_id", 1), ("video_id", 1)], {}),

            # Daily tracking
            ("daily_tracking", [("user_id", 1), ("date", 1)], {}),

            # Liked songs
            ("liked_songs", [("user_id", 1), ("liked_at", -1)], {}),
            ("liked_songs", [("user_id", 1), ("video_id", 1)], {}),

            # Recommendation graph
            ("recommendation_graph", "track_id", {"unique": True}),

            # Link extraction history
            ("link_history", [("user_id", 1), ("extracted_at", -1)], {}),

            # Search history
            ("search_history", [("user_id", 1), ("searched_at", -1)], {}),
            ("search_history", [("user_id", 1), ("query_norm", 1)], {"unique": True}),

            # Self-hosted lossless media servers
            ("media_providers", [("user_id", 1), ("created_at", -1)], {}),

            # Revoked tokens (for logout / token rotation)
            ("revoked_tokens", "token", {"unique": True}),
            ("revoked_tokens", "jti", {"sparse": True}),
            ("revoked_tokens", "revoked_at", {"expireAfterSeconds": 86400 * 30}),

            # Per-device user sessions (multi-device auth & selective revocation)
            ("user_sessions", [("user_id", 1), ("revoked_at", 1), ("last_seen_at", -1)], {}),
            ("user_sessions", "expires_at", {"expireAfterSeconds": 0}),

            # Email OTPs (account verification & password reset)
            ("email_otps", [("email", 1), ("purpose", 1)], {"unique": True}),
            ("email_otps", "expires_at", {"expireAfterSeconds": 0}),

            # TTL Caches: automatic pruning of expired entries
            ("stream_cache", "expires_at", {"expireAfterSeconds": 0}),
            ("search_cache", "cached_at", {"expireAfterSeconds": 86400 * 2}),
            ("recommendation_cache", "cached_at", {"expireAfterSeconds": 86400}),
            ("song_cache", "cached_at", {"expireAfterSeconds": 86400 * 7}),
            ("lyrics_cache", "cached_at", {"expireAfterSeconds": 86400 * 30}),
            ("artist_image_cache", "cached_at", {"expireAfterSeconds": 86400 * 30}),
            ("artwork_cache", "cached_at", {"expireAfterSeconds": 86400 * 30}),

            # Backend Ops Telemetry & Audit Logs (TTL-bounded)
            ("ops_telemetry_hourly", "hour_start", {"expireAfterSeconds": 86400 * 30}),
            ("ops_error_events", "ts", {"expireAfterSeconds": 86400 * 14}),
            ("ops_error_events", [("route", 1), ("ts", -1)], {}),
            ("ops_feature_events", "ts", {"expireAfterSeconds": 86400 * 30}),
            ("ops_feature_events", [("feature", 1), ("ts", -1)], {}),
            ("ops_audit_logs", "ts", {"expireAfterSeconds": 86400 * 90}),
        ]

        for coll_name, keys, kwargs in index_definitions:
            try:
                coll = self.db[coll_name]
                await coll.create_index(keys, **kwargs)
            except Exception as e:
                if getattr(e, "code", None) == 85 and isinstance(keys, str) and "expireAfterSeconds" in kwargs:
                    try:
                        await self.db[coll_name].drop_index(f"{keys}_1")
                        await self.db[coll_name].create_index(keys, **kwargs)
                        continue
                    except Exception as inner_e:
                        logger.debug(f"Index upgrade skipped for {coll_name} ({keys}): {inner_e}")
                logger.debug(f"Index creation note for {coll_name} ({keys}): {e}")

        logger.info("✅ Database indexes verified and created")

    async def disconnect(self) -> None:
        """Close the MongoDB connection cleanly."""
        if self.client:
            self.client.close()
            self.client = None
            self.db = None
            logger.info("🔌 Disconnected from MongoDB")

    def get_collection(self, name: str):
        """Get a MongoDB collection by name."""
        return self.db[name]


# Singleton database instance
database = Database()


def get_db() -> AsyncIOMotorDatabase:
    """Dependency injection helper to get the database instance."""
    return database.db
