"""Asciicast v2 output and resize stream. Never persist raw keyboard input."""

from __future__ import annotations

import codecs
import hashlib
import json
import logging
from datetime import UTC
from time import monotonic
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import (
    HASH_ALGORITHM_HMAC_SHA256,
    _to_audit_event,
    audit_service,
    verify_event_hash,
)
from app.graphical.recording import GraphicalRecordingHandle, GraphicalRecordingStore
from app.models.audit import AuditEventModel
from app.models.session_recording import SessionCommandEvent, SessionRecording

logger = logging.getLogger(__name__)
FORMAT = "asciicast-v2"


class RecordingError(Exception):
    pass


def _json_line(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def command_bytes(event: SessionCommandEvent) -> bytes:
    stamp = event.occurred_at
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return _json_line(
        [
            event.sequence,
            event.command,
            event.output_excerpt,
            event.exit_code,
            stamp.astimezone(UTC).isoformat(),
        ]
    )


class TerminalRecording:
    def __init__(self, db: AsyncSession, row: SessionRecording, store: GraphicalRecordingStore):
        self.db = db
        self.row = row
        self.store = store
        self.handle: GraphicalRecordingHandle | None = None
        self.start = monotonic()
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.commands = hashlib.sha256()

    async def begin(self, *, width: int = 80, height: int = 24, term: str = "xterm-256color") -> None:
        rec = self.row
        rec.recording_format = FORMAT
        self.db.add(rec)
        await self.db.commit()
        self.handle = await self.store.begin(recording_id=rec.id, tenant_id=rec.tenant_id)
        await self.store.write(
            self.handle,
            _json_line(
                {
                    "version": 2,
                    "width": width,
                    "height": height,
                    "timestamp": int(rec.started_at.timestamp()),
                    "env": {"TERM": term},
                    "mode": "raw_pty",
                }
            ),
        )

    async def frame(self, kind: str, data: str) -> None:
        if not data:
            return
        if self.handle is None:
            raise RecordingError
        try:
            await self.store.write(
                self.handle, _json_line([round(monotonic() - self.start, 6), kind, data])
            )
        except Exception as exc:
            raise RecordingError from exc

    async def output(self, data: bytes) -> None:
        await self.frame("o", self.decoder.decode(data))

    async def seal(self) -> None:
        await self.frame("o", self.decoder.decode(b"", final=True))
        if self.handle is None:
            raise RecordingError
        manifest = await self.store.finalize(self.handle)
        rec = self.row
        rec.status = "closed"
        rec.storage_uri = manifest.storage_uri
        rec.content_sha256 = manifest.content_sha256
        rec.commands_sha256 = self.commands.hexdigest()
        rec.byte_count = manifest.byte_count
        rec.ended_at = manifest.ended_at
        await audit_service.stage_event(
            self.db,
            AuditEventCreate(
                event_type="session.recording.sealed",
                category=AuditCategory.session,
                action="seal",
                resource_type="session_recording",
                resource_id=str(rec.id),
                session_id=rec.session_id,
                severity=AuditSeverity.low,
                metadata=_metadata(rec),
            ),
            {"id": rec.subject_id, "tenant_id": rec.tenant_id},
        )
        await self.db.commit()

    async def abort(self) -> None:
        if self.handle and not self.handle.finalized:
            try:
                await self.store.abort(self.handle, reason="RECORDING_WRITE_FAILED")
            except Exception:
                logger.error("terminal recording spool cleanup failed", extra={"recording_id": self.row.id})


def _metadata(rec: SessionRecording) -> dict[str, Any]:
    return {
        "content_sha256": rec.content_sha256,
        "commands_sha256": rec.commands_sha256,
        "byte_count": rec.byte_count,
        "format": rec.recording_format,
        "protocol": rec.protocol,
        "asset_id": rec.asset_id,
        "account_id": rec.account_id,
        "subject_id": rec.subject_id,
        "storage_uri_sha256": hashlib.sha256(rec.storage_uri.encode()).hexdigest(),
    }


async def verified_cast(
    db: AsyncSession, rec: SessionRecording, store: GraphicalRecordingStore
) -> bytes:
    seal = await db.scalar(
        select(AuditEventModel).filter_by(
            tenant_id=rec.tenant_id,
            session_id=rec.session_id,
            resource_type="session_recording",
            resource_id=str(rec.id),
            event_type="session.recording.sealed",
        )
    )
    if (
        not seal
        or seal.hash_algorithm != HASH_ALGORITHM_HMAC_SHA256
        or seal.event_metadata != _metadata(rec)
        or not verify_event_hash(_to_audit_event(seal))
    ):
        raise RecordingError
    digest = hashlib.sha256()
    events = await db.stream_scalars(
        select(SessionCommandEvent)
        .filter_by(
            tenant_id=rec.tenant_id,
            recording_id=rec.id,
            session_id=rec.session_id,
        )
        .order_by(SessionCommandEvent.sequence, SessionCommandEvent.id)
        .execution_options(yield_per=200)
    )
    async for event in events:
        digest.update(command_bytes(event))
    if digest.hexdigest() != rec.commands_sha256:
        raise RecordingError
    data = await store.read_playback_content(rec.id, tenant_id=rec.tenant_id)
    if len(data) != rec.byte_count or hashlib.sha256(data).hexdigest() != rec.content_sha256:
        raise RecordingError
    return data
