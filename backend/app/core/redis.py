from redis.asyncio import Redis

from app.core.config import Settings


def create_redis(settings: Settings) -> Redis:
    """Build the client. Nothing connects until the first command."""
    return Redis.from_url(settings.redis_url.get_secret_value(), decode_responses=True)
