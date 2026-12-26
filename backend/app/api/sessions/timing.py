import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.workflow import JitGrantModel
from app.services.tenant_settings import load_setting_map


async def idle_seconds(db: AsyncSession, tenant: str) -> int:
    return int((await load_setting_map(db, tenant))["session_idle_timeout_minutes"]) * 60


async def expiries(db: AsyncSession, tenant: str, ids: set[str]) -> dict[str, str]:
    if not ids - {""}:
        return {}
    rows = await db.execute(
        select(JitGrantModel.id, JitGrantModel.expires_at).where(
            JitGrantModel.tenant_id == tenant, JitGrantModel.id.in_(ids)
        )
    )
    return {key: (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).isoformat() for key, dt in rows}


@dataclass
class SessionClock:
    idle_timeout_seconds: int
    grant_expires_at: str | None
    last_input: float = field(default_factory=monotonic)
    warned: bool = False

    def touch(self) -> None:
        self.last_input = monotonic()
        self.warned = False

    def ready(self, mode: str) -> dict[str, str | int | None]:
        self.touch()
        return {
            "type": "ready",
            "terminal_mode": mode,
            "grant_expires_at": self.grant_expires_at,
            "idle_timeout_seconds": self.idle_timeout_seconds,
        }

    def seconds_until_event(self) -> float:
        """距下一次空闲告警、空闲超时或授权到期的秒数，监听循环据此提前醒来。"""

        warn = 0 if self.warned else min(120, self.idle_timeout_seconds // 2)
        remaining = self.idle_timeout_seconds - warn - (monotonic() - self.last_input)
        if self.grant_expires_at:
            expiry = datetime.fromisoformat(self.grant_expires_at) - datetime.now(UTC)
            remaining = min(remaining, expiry.total_seconds())
        return remaining

    def tick(self) -> dict[str, str | int] | None:
        if self.grant_expires_at and datetime.fromisoformat(self.grant_expires_at) <= datetime.now(
            UTC
        ):
            return {"type": "terminated", "reason": "GRANT_EXPIRED"}
        remaining = self.idle_timeout_seconds - int(monotonic() - self.last_input)
        if remaining <= 0:
            return {"type": "terminated", "reason": "IDLE_TIMEOUT"}
        if remaining <= min(120, self.idle_timeout_seconds // 2) and not self.warned:
            self.warned = True
            return {"type": "idle_warning", "remaining_seconds": remaining}
        return None


class TimedGraphicalSocket:
    """Keep JSON control frames out of the binary Guacamole stream."""

    def __init__(self, websocket: WebSocket, clock: SessionClock):
        self.websocket = websocket
        self.clock = clock

    async def send_bytes(self, data: bytes) -> None:
        await self.websocket.send_bytes(data)

    async def receive_bytes(self) -> bytes:
        while True:
            msg = await self.websocket.receive()
            if msg["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(msg["code"])
            data: bytes | None = msg.get("bytes")
            if data is not None:
                if data.startswith((b"3.key,", b"5.mouse,", b"9.clipboard,")):
                    self.clock.touch()
                return data
            if json.loads(msg["text"]) != {"type": "keepalive"}:
                raise ValueError("INVALID_CONTROL_FRAME")
            self.clock.touch()


async def session_clock(db: AsyncSession, tenant: str, grant_id: str) -> SessionClock:
    return SessionClock(
        await idle_seconds(db, tenant), (await expiries(db, tenant, {grant_id})).get(grant_id)
    )
