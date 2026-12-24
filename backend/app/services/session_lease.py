"""Single-writer leases, shared by all gateway transports."""

from dataclasses import dataclass
from time import monotonic
from typing import Any, Protocol
from uuid import uuid4


@dataclass(frozen=True)
class LeaseToken:
    owner_instance_id: str
    attach_id: str

    @property
    def value(self) -> str:
        return f"{self.owner_instance_id}:{self.attach_id}"


class SessionAttachLock(Protocol):
    async def acquire(
        self, session_id: str, owner_instance_id: str, ttl_seconds: int
    ) -> LeaseToken | None: ...
    async def renew(self, session_id: str, token: LeaseToken, ttl_seconds: int) -> bool: ...
    async def release(self, session_id: str, token: LeaseToken) -> bool: ...
    async def get_owner(self, session_id: str) -> dict[str, str] | None: ...

    async def is_attached(self, session_id: str) -> bool:
        return await self.get_owner(session_id) is not None


class MemorySessionAttachLock(SessionAttachLock):
    def __init__(self) -> None:
        self._leases: dict[str, tuple[LeaseToken, float]] = {}

    def _current(self, sid: str) -> LeaseToken | None:
        entry = self._leases.get(sid)
        if entry and entry[1] > monotonic():
            return entry[0]
        self._leases.pop(sid, None)
        return None

    async def acquire(
        self, session_id: str, owner_instance_id: str, ttl_seconds: int
    ) -> LeaseToken | None:
        if self._current(session_id):
            return None
        token = LeaseToken(owner_instance_id, uuid4().hex)
        self._leases[session_id] = token, monotonic() + ttl_seconds
        return token

    async def renew(self, session_id: str, token: LeaseToken, ttl_seconds: int) -> bool:
        if self._current(session_id) != token:
            return False
        self._leases[session_id] = token, monotonic() + ttl_seconds
        return True

    async def release(self, session_id: str, token: LeaseToken) -> bool:
        if self._current(session_id) != token:
            return False
        del self._leases[session_id]
        return True

    async def get_owner(self, session_id: str) -> dict[str, str] | None:
        token = self._current(session_id)
        return {"owner_instance_id": token.owner_instance_id} if token else None


_COMPARE = "if redis.call('get', KEYS[1]) ~= ARGV[1] then return 0 end "
_RENEW = _COMPARE + "return redis.call('pexpire', KEYS[1], ARGV[2])"
_RELEASE = _COMPARE + "return redis.call('del', KEYS[1])"


class RedisSessionAttachLock(SessionAttachLock):
    def __init__(self, redis: Any, prefix: str = "jg:gateway:attach:") -> None:
        self.redis = redis
        self.prefix = prefix

    async def acquire(
        self, session_id: str, owner_instance_id: str, ttl_seconds: int
    ) -> LeaseToken | None:
        token = LeaseToken(owner_instance_id, uuid4().hex)
        ok = await self.redis.set(
            self.prefix + session_id, token.value, nx=True, px=ttl_seconds * 1000
        )
        return token if ok else None

    async def renew(self, session_id: str, token: LeaseToken, ttl_seconds: int) -> bool:
        return bool(
            await self.redis.eval(
                _RENEW, 1, self.prefix + session_id, token.value, ttl_seconds * 1000
            )
        )

    async def release(self, session_id: str, token: LeaseToken) -> bool:
        return bool(await self.redis.eval(_RELEASE, 1, self.prefix + session_id, token.value))

    async def get_owner(self, session_id: str) -> dict[str, str] | None:
        value = await self.redis.get(self.prefix + session_id)
        if isinstance(value, bytes):
            value = value.decode()
        return {"owner_instance_id": value.rsplit(":", 1)[0]} if value else None


class GatewayInstanceRegistry:
    """A process incarnation cannot unregister a replacement with the same ID."""

    def __init__(self, store: SessionAttachLock, instance_id: str, ttl: int) -> None:
        self.store = store
        self.instance_id = instance_id
        self.ttl = ttl
        self._token: LeaseToken | None = None

    async def heartbeat(self) -> None:
        if self._token and await self.store.renew(self.instance_id, self._token, self.ttl):
            return
        self._token = await self.store.acquire(self.instance_id, self.instance_id, self.ttl)
        if not self._token:
            raise RuntimeError("Duplicate gateway INSTANCE_ID")

    async def is_alive(self, instance_id: str) -> bool:
        return await self.store.is_attached(instance_id)

    async def deregister(self) -> None:
        if self._token:
            await self.store.release(self.instance_id, self._token)
            self._token = None
