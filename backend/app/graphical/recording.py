"""#t70 图形录像存储抽象与本地开发适配器。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.graphical.failure_reason import coerce_graphical_failure_reason
from app.models.session_recording import SessionCommandEvent, SessionRecording

_SAFE_TENANT = re.compile(r"^[A-Za-z0-9._-]+$")


class GraphicalRecordingStore(Protocol):
    """图形录像文件存储契约，可由本地或对象存储适配器实现。"""

    async def begin(self, *, recording_id: int, tenant_id: str) -> GraphicalRecordingHandle: ...

    async def write(self, handle: GraphicalRecordingHandle, data: bytes) -> None: ...

    async def finalize(
        self, handle: GraphicalRecordingHandle
    ) -> GraphicalRecordingManifest: ...

    async def abort(self, handle: GraphicalRecordingHandle, *, reason: str) -> None: ...

    async def get_playback_manifest(
        self, recording_id: int, *, tenant_id: str
    ) -> GraphicalRecordingManifest: ...

    async def read_playback_content(self, recording_id: int, *, tenant_id: str) -> bytes: ...

    def storage_uri_for(self, recording_id: int, *, tenant_id: str) -> str: ...


class GraphicalRecordingError(ValueError):
    """可安全返回给录像控制面的错误。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class GraphicalRecordingManifest:
    """已完成录像的可播放元数据，不包含凭据或原始连接参数。"""

    recording_id: int
    tenant_id: str
    status: str
    storage_uri: str
    byte_count: int
    content_sha256: str
    started_at: datetime
    ended_at: datetime


@dataclass
class GraphicalRecordingHandle:
    """正在写入的临时录像句柄。路径不进入 repr，避免泄露本地布局。"""

    recording_id: int
    tenant_id: str
    started_at: datetime
    temp_path: Path = field(repr=False)
    final_path: Path = field(repr=False)
    manifest_path: Path = field(repr=False)
    content_sha256: hashlib._Hash = field(repr=False)
    byte_count: int = 0
    finalized: bool = False


@dataclass(frozen=True)
class GraphicalCommandMark:
    """重放时间轴上的一条命令事件，尚未脱敏分级。"""

    offset_ms: int
    command: str
    output_excerpt: str
    exit_code: int | None


@dataclass(frozen=True)
class GraphicalPlaybackSession:
    """控制台重放所需的脱敏会话元数据 + 已校验 manifest。"""

    recording_id: int
    tenant_id: str
    status: str
    storage_uri: str
    byte_count: int
    content_sha256: str
    started_at: datetime
    ended_at: datetime
    session_id: str
    subject_id: str
    asset_id: str
    account_id: str
    protocol: str
    audit_marks_ms: tuple[int, ...] = ()
    command_marks: tuple[GraphicalCommandMark, ...] = ()


class LocalGraphicalRecordingStore:
    """本地持久卷与对象存储的暂存文件共用原子发布流程。"""

    def __init__(self, root: str | Path, *, terminal: bool = False) -> None:
        self._directory, self._extension = ("terminal", "cast") if terminal else ("graphical", "guac")
        self._root = Path(root)
        # A pre-provisioned volume root may belong to the container runtime.
        if not self._root.is_dir():
            self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._root.chmod(0o700)

    @staticmethod
    def _prepare_directory(directory: Path) -> None:
        for path in (directory.parent, directory):
            path.mkdir(mode=0o700, exist_ok=True)
            path.chmod(0o700, follow_symlinks=False)

    @staticmethod
    def _create_private_file(path: Path, data: bytes = b"") -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)

    async def begin(self, *, recording_id: int, tenant_id: str) -> GraphicalRecordingHandle:
        """创建不可播放的 `.part` 文件，直到 finalize 才出现播放 manifest。"""

        if recording_id <= 0:
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_ID_INVALID")
        tenant_key = self._tenant_key(tenant_id)
        directory = self._root / tenant_key / self._directory
        await asyncio.to_thread(self._prepare_directory, directory)
        temp_path, final_path, manifest_path = self._paths(
            tenant_key, recording_id
        )
        if final_path.exists() or manifest_path.exists():
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_EXISTS")
        if temp_path.exists():
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_IN_PROGRESS")
        await asyncio.to_thread(self._create_private_file, temp_path)
        return GraphicalRecordingHandle(
            recording_id=recording_id,
            tenant_id=tenant_id,
            started_at=datetime.now(UTC),
            temp_path=temp_path,
            final_path=final_path,
            manifest_path=manifest_path,
            content_sha256=hashlib.sha256(),
        )

    async def write(self, handle: GraphicalRecordingHandle, data: bytes) -> None:
        """追加图形录像字节并更新内存 hash；不接受已结束句柄。"""

        self._ensure_open(handle)
        if not isinstance(data, bytes):
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_DATA_INVALID")
        await asyncio.to_thread(self._append, handle.temp_path, data)
        handle.content_sha256.update(data)
        handle.byte_count += len(data)

    async def finalize(self, handle: GraphicalRecordingHandle) -> GraphicalRecordingManifest:
        """先原子移动内容，再原子写 manifest；只有两者都存在才可播放。"""

        self._ensure_open(handle)
        ended_at = datetime.now(UTC)
        manifest = GraphicalRecordingManifest(
            recording_id=handle.recording_id,
            tenant_id=handle.tenant_id,
            status="completed",
            storage_uri=self._storage_uri(handle.tenant_id, handle.recording_id),
            byte_count=handle.byte_count,
            content_sha256=handle.content_sha256.hexdigest(),
            started_at=handle.started_at,
            ended_at=ended_at,
        )
        manifest_json = json.dumps(
            {
                "recording_id": manifest.recording_id,
                "tenant_id": manifest.tenant_id,
                "status": manifest.status,
                "storage_uri": manifest.storage_uri,
                "byte_count": manifest.byte_count,
                "content_sha256": manifest.content_sha256,
                "started_at": manifest.started_at.isoformat(),
                "ended_at": manifest.ended_at.isoformat(),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        manifest_temp = handle.manifest_path.with_suffix(".manifest.json.part")
        await asyncio.to_thread(os.replace, handle.temp_path, handle.final_path)
        await asyncio.to_thread(self._write_atomic, manifest_temp, handle.manifest_path, manifest_json)
        handle.finalized = True
        return manifest

    async def abort(self, handle: GraphicalRecordingHandle, *, reason: str) -> None:
        """删除临时文件；未完成录像不会留下可播放 manifest。"""

        self._ensure_open(handle)
        await asyncio.to_thread(handle.temp_path.unlink, missing_ok=True)
        handle.finalized = True

    async def get_playback_manifest(
        self, recording_id: int, *, tenant_id: str
    ) -> GraphicalRecordingManifest:
        """只返回同租户、已完成且内容文件存在的录像。"""

        tenant_key = self._tenant_key(tenant_id)
        _temp_path, final_path, manifest_path = self._paths(tenant_key, recording_id)
        if _temp_path.exists():
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_NOT_READY")
        if not manifest_path.exists() or not final_path.exists():
            for candidate in self._root.glob(f"*/{self._directory}/{recording_id}.manifest.json"):
                if candidate != manifest_path and candidate.exists():
                    raise GraphicalRecordingError("GRAPHICAL_RECORDING_SCOPE_MISMATCH")
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_NOT_FOUND")
        data = await asyncio.to_thread(manifest_path.read_text, encoding="utf-8")
        payload = json.loads(data)
        if payload.get("tenant_id") != tenant_id:
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_SCOPE_MISMATCH")
        if payload.get("status") != "completed":
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_NOT_READY")
        return GraphicalRecordingManifest(
            recording_id=int(payload["recording_id"]),
            tenant_id=str(payload["tenant_id"]),
            status=str(payload["status"]),
            storage_uri=str(payload["storage_uri"]),
            byte_count=int(payload["byte_count"]),
            content_sha256=str(payload["content_sha256"]),
            started_at=datetime.fromisoformat(str(payload["started_at"])),
            ended_at=datetime.fromisoformat(str(payload["ended_at"])),
        )

    async def read_playback_content(self, recording_id: int, *, tenant_id: str) -> bytes:
        manifest = await self.get_playback_manifest(recording_id, tenant_id=tenant_id)
        tenant_key = self._tenant_key(tenant_id)
        _temp_path, final_path, _manifest_path = self._paths(tenant_key, recording_id)
        data = await asyncio.to_thread(final_path.read_bytes)
        if (
            len(data) != manifest.byte_count
            or hashlib.sha256(data).hexdigest() != manifest.content_sha256
        ):
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_INTEGRITY_ERROR")
        return data

    @staticmethod
    def _append(path: Path, data: bytes) -> None:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_APPEND), "ab") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    @staticmethod
    def _write_atomic(temp_path: Path, final_path: Path, data: bytes) -> None:
        LocalGraphicalRecordingStore._create_private_file(temp_path, data)
        os.replace(temp_path, final_path)

    @staticmethod
    def _ensure_open(handle: GraphicalRecordingHandle) -> None:
        if handle.finalized:
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_FINALIZED")

    @staticmethod
    def _tenant_key(tenant_id: str) -> str:
        if tenant_id in {"", ".", ".."} or not _SAFE_TENANT.fullmatch(tenant_id):
            raise GraphicalRecordingError("GRAPHICAL_TENANT_INVALID")
        return tenant_id

    def _paths(self, tenant_key: str, recording_id: int) -> tuple[Path, Path, Path]:
        directory = self._root / tenant_key / self._directory
        return (
            directory / f"{recording_id}.{self._extension}.part",
            directory / f"{recording_id}.{self._extension}",
            directory / f"{recording_id}.manifest.json",
        )

    def _storage_uri(self, tenant_id: str, recording_id: int) -> str:
        return f"local://{self._tenant_key(tenant_id)}/{self._directory}/{recording_id}.{self._extension}"

    def storage_uri_for(self, recording_id: int, *, tenant_id: str) -> str:
        """返回稳定的最终存储 URI；pending 文件不会使用该 URI 播放。"""

        return self._storage_uri(tenant_id, recording_id)

    def pending_exists(self, recording_id: int, *, tenant_id: str) -> bool:
        """判断本地 spool 是否仍有未 finalize 的临时文件。"""

        tenant_key = self._tenant_key(tenant_id)
        temp_path, _final_path, _manifest_path = self._paths(tenant_key, recording_id)
        return temp_path.exists()


class GraphicalRecordingCoordinator:
    """协调 SessionRecording 元数据与图形文件 store 的生命周期。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        store: GraphicalRecordingStore,
    ) -> None:
        self._session_factory = session_factory
        self._store = store

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        return self._session_factory

    async def begin(
        self,
        *,
        tenant_id: str,
        session_id: str,
        subject_id: str,
        asset_id: str,
        account_id: str,
        protocol: str,
    ) -> tuple[int, GraphicalRecordingHandle]:
        """先建 recording 元数据，再创建临时文件；任一失败都不完成事务。"""

        handle: GraphicalRecordingHandle | None = None
        try:
            async with self._session_factory.begin() as session:
                recording = SessionRecording(
                    tenant_id=tenant_id,
                    session_id=session_id,
                    subject_id=subject_id,
                    asset_id=asset_id,
                    account_id=account_id,
                    protocol=protocol,
                    status="recording",
                    storage_uri="",
                )
                session.add(recording)
                await session.flush()
                recording.storage_uri = self._store.storage_uri_for(
                    recording.id, tenant_id=tenant_id
                )
                handle = await self._store.begin(
                    recording_id=recording.id,
                    tenant_id=tenant_id,
                )
                recording.storage_uri = handle_storage_uri = self._store.storage_uri_for(
                    recording.id, tenant_id=tenant_id
                )
                if handle_storage_uri != recording.storage_uri:  # pragma: no cover - 防御性不变量
                    raise RuntimeError("GRAPHICAL_RECORDING_STORAGE_URI_MISMATCH")
                return recording.id, handle
        except Exception:
            if handle is not None:
                await self._store.abort(handle, reason="recording_begin_failed")
            raise

    async def finalize(
        self,
        recording_id: int,
        *,
        tenant_id: str,
        handle: GraphicalRecordingHandle,
    ) -> GraphicalRecordingManifest:
        """完成文件后提交 DB manifest 字段；pending 录像不变为 completed。"""

        manifest = await self._store.finalize(handle)
        async with self._session_factory.begin() as session:
            recording = await self._load(session, recording_id, tenant_id)
            if recording.status != "recording":
                raise GraphicalRecordingError("GRAPHICAL_RECORDING_STATE_INVALID")
            recording.status = "completed"
            recording.storage_uri = manifest.storage_uri
            recording.content_sha256 = manifest.content_sha256
            recording.byte_count = manifest.byte_count
            recording.failure_reason = ""
            recording.ended_at = manifest.ended_at
        return manifest

    async def write(self, handle: GraphicalRecordingHandle, data: bytes) -> None:
        """把 proxy 收到的 guacd 服务端字节写入当前录像。"""

        await self._store.write(handle, data)

    async def abort(
        self,
        recording_id: int,
        *,
        tenant_id: str,
        handle: GraphicalRecordingHandle,
        reason: str,
    ) -> None:
        """删除临时文件并把同租户 recording 置为 failed。

        ``failure_reason`` 只保留白名单码或异常类名。其它文本改成
        ``GRAPHICAL_GATEWAY_FAILED``，临时文件删除使用同一个收口后的值。
        """

        stored = coerce_graphical_failure_reason(reason)
        await self._store.abort(handle, reason=stored)
        async with self._session_factory.begin() as session:
            recording = await self._load(session, recording_id, tenant_id)
            if recording.status != "recording":
                raise GraphicalRecordingError("GRAPHICAL_RECORDING_STATE_INVALID")
            recording.status = "failed"
            recording.failure_reason = stored
            recording.ended_at = datetime.now(UTC)

    async def get_playback_manifest(
        self, recording_id: int, *, tenant_id: str
    ) -> GraphicalRecordingManifest:
        """读取同租户 completed manifest，并校验 DB 元数据与文件 manifest 一致。"""

        async with self._session_factory() as session:
            recording = await self._load(session, recording_id, tenant_id)
            if recording.status != "completed":
                raise GraphicalRecordingError("GRAPHICAL_RECORDING_NOT_READY")
            manifest = await self._store.get_playback_manifest(
                recording_id, tenant_id=tenant_id
            )
            if (
                manifest.content_sha256 != recording.content_sha256
                or manifest.byte_count != recording.byte_count
            ):
                raise GraphicalRecordingError("GRAPHICAL_RECORDING_INTEGRITY_ERROR")
            return manifest

    async def read_playback_content(self, recording_id: int, *, tenant_id: str) -> bytes:
        """读取已完成录像并再次校验长度与 SHA-256。"""

        manifest = await self.get_playback_manifest(recording_id, tenant_id=tenant_id)
        data = await self._store.read_playback_content(recording_id, tenant_id=tenant_id)
        if (
            len(data) != manifest.byte_count
            or hashlib.sha256(data).hexdigest() != manifest.content_sha256
        ):
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_INTEGRITY_ERROR")
        return data


    async def get_playback_session(
        self, recording_id: int, *, tenant_id: str
    ) -> GraphicalPlaybackSession:
        """同租户 + completed + hash 一致才返回；跨租户视为不存在。"""

        manifest = await self.get_playback_manifest(recording_id, tenant_id=tenant_id)
        async with self._session_factory() as session:
            recording = await self._load(session, recording_id, tenant_id)
            marks = await self._audit_marks(session, recording)
        return GraphicalPlaybackSession(
            recording_id=manifest.recording_id,
            tenant_id=manifest.tenant_id,
            status=manifest.status,
            storage_uri=manifest.storage_uri,
            byte_count=manifest.byte_count,
            content_sha256=manifest.content_sha256,
            started_at=manifest.started_at,
            ended_at=manifest.ended_at,
            session_id=recording.session_id,
            subject_id=recording.subject_id,
            asset_id=recording.asset_id,
            account_id=recording.account_id,
            protocol=recording.protocol,
            audit_marks_ms=tuple(mark.offset_ms for mark in marks),
            command_marks=marks,
        )

    async def find_replayable_by_session(
        self, session_id: str, *, tenant_id: str
    ) -> GraphicalPlaybackSession | None:
        """按会话查找可重放图形录像；不存在或未完成返回 None（调用方映射 404）。"""

        if not session_id.strip():
            return None
        async with self._session_factory() as session:
            result = await session.execute(
                select(SessionRecording)
                .where(SessionRecording.tenant_id == tenant_id)
                .where(SessionRecording.session_id == session_id)
                .where(SessionRecording.status == "completed")
                .where(SessionRecording.protocol.in_(("rdp", "vnc")))
                .where(SessionRecording.content_sha256 != "")
                .where(SessionRecording.byte_count > 0)
                .order_by(SessionRecording.id.desc())
                .limit(1)
            )
            recording = result.scalar_one_or_none()
            if recording is None:
                return None
            recording_id = recording.id
        try:
            return await self.get_playback_session(recording_id, tenant_id=tenant_id)
        except GraphicalRecordingError:
            return None

    async def list_replayable_session_ids(
        self, session_ids: list[str], *, tenant_id: str
    ) -> dict[str, int]:
        """批量返回 session_id → recording_id（仅 completed 且可播）。"""

        cleaned = [item for item in session_ids if item and item.strip()]
        if not cleaned:
            return {}
        async with self._session_factory() as session:
            result = await session.execute(
                select(SessionRecording)
                .where(SessionRecording.tenant_id == tenant_id)
                .where(SessionRecording.session_id.in_(cleaned))
                .where(SessionRecording.status == "completed")
                .where(SessionRecording.protocol.in_(("rdp", "vnc")))
                .where(SessionRecording.content_sha256 != "")
                .where(SessionRecording.byte_count > 0)
                .order_by(SessionRecording.id.desc())
            )
            mapping: dict[str, int] = {}
            for recording in result.scalars().all():
                if recording.session_id not in mapping:
                    mapping[recording.session_id] = recording.id
            return mapping

    @staticmethod
    async def _audit_marks(
        session: AsyncSession, recording: SessionRecording
    ) -> tuple[GraphicalCommandMark, ...]:
        """审核/命令标记相对录像开始的毫秒偏移；无标记则空。"""

        if recording.started_at is None:
            return ()
        result = await session.execute(
            select(SessionCommandEvent)
            .where(SessionCommandEvent.tenant_id == recording.tenant_id)
            .where(SessionCommandEvent.recording_id == recording.id)
            .order_by(SessionCommandEvent.sequence.asc(), SessionCommandEvent.id.asc())
        )
        marks: list[GraphicalCommandMark] = []
        start = recording.started_at
        for event in result.scalars().all():
            if event.occurred_at is None:
                continue
            delta = int((event.occurred_at - start).total_seconds() * 1000)
            if delta >= 0:
                marks.append(GraphicalCommandMark(
                    offset_ms=delta,
                    command=event.command,
                    output_excerpt=event.output_excerpt,
                    exit_code=event.exit_code,
                ))
        return tuple(marks)


    @staticmethod
    async def _load(
        session: AsyncSession, recording_id: int, tenant_id: str
    ) -> SessionRecording:
        result = await session.execute(
            select(SessionRecording)
            .where(SessionRecording.id == recording_id)
            .where(SessionRecording.tenant_id == tenant_id)
        )
        recording = result.scalar_one_or_none()
        if recording is None:
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_NOT_FOUND")
        return recording
