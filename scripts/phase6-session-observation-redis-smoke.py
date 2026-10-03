#!/usr/bin/env python3
"""Phase 6 #t78：真实 Redis pub/sub 会话观察 broker smoke。"""

from __future__ import annotations

import asyncio
import os

from redis.asyncio import Redis

from app.services.session_observation import RedisSessionObservationBroker


async def main() -> None:
    redis_url = os.environ.get("SESSION_OBSERVATION_REDIS_URL", "").strip()
    if not redis_url:
        raise RuntimeError("SESSION_OBSERVATION_REDIS_URL is required")

    publisher_redis = Redis.from_url(redis_url, decode_responses=False)
    subscriber_redis = Redis.from_url(redis_url, decode_responses=False)
    publisher = RedisSessionObservationBroker(
        publisher_redis,
        channel_prefix="janusgate:smoke:session-observation",
    )
    subscriber = RedisSessionObservationBroker(
        subscriber_redis,
        channel_prefix="janusgate:smoke:session-observation",
    )
    subscription = await subscriber.subscribe("session-smoke")
    event = {
        "type": "session.command",
        "session_id": "session-smoke",
        "sequence": 1,
        "command": "whoami",
        "output_excerpt": "uid=1000",
    }
    try:
        await publisher.publish("session-smoke", event)
        received = await subscription.receive(timeout=3.0)
        if received != event:
            raise RuntimeError("Redis observation event mismatch")
    finally:
        await subscription.aclose()
        await publisher_redis.aclose()
        await subscriber_redis.aclose()
    print("Redis session observation smoke passed")


if __name__ == "__main__":
    asyncio.run(main())
