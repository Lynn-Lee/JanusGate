"""Session-bound SFTP. Absolute API paths are relative to the remote login directory."""

import hashlib
import posixpath
import stat
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import quote
from uuid import uuid4

import asyncssh
from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason
from app.api.audits.schemas import AuditCategory, TypedAuditLogCreate
from app.api.audits.typed import record_typed_event
from app.api.sessions.access import load_session
from app.api.sessions.service import ConnectorDispatchRequest
from app.connectors.asset_vault_resolver import AssetVaultSessionConnectionResolver
from app.connectors.session_runtime import build_production_session_resolver
from app.connectors.ssh_channel import SshChannel, SshChannelError
from app.core.config import settings
from app.core.database import get_db
from app.core.deps import current_login_user
from app.models.session import SessionModel
from app.models.workflow import JitGrantModel
from app.rbac.permissions import has_any_permission, has_permission

router = APIRouter(prefix="/sessions/{session_id}/sftp", tags=["SFTP"])


class Entry(BaseModel):
    name: str
    path: str
    is_dir: bool
    size: int
    mode: str
    mtime: int | None


class Directory(BaseModel):
    path: str
    entries: list[Entry]
    max_upload_bytes: int
    readonly: bool


class Transfer(BaseModel):
    path: str
    size: int
    sha256: str


class Path(BaseModel):
    path: str = Field(max_length=4096)


class Delete(Path):
    reason: str | None = Field(default=None, min_length=1, max_length=500, pattern=r"\S")


class Rename(BaseModel):
    old_path: str
    new_path: str


def normalized(path: str, *, root: bool = False) -> str:
    parts = path.split("/")
    if (
        not path.startswith("/")
        or len(path) > 4096
        or "\\" in path
        or ".." in parts
        or any(ord(c) < 32 or ord(c) == 127 for c in path)
    ):
        raise HTTPException(400, "SFTP_INVALID_PATH")
    clean = posixpath.normpath("/" + path.lstrip("/"))
    if clean == "/" and not root:
        raise HTTPException(400, "SFTP_INVALID_PATH")
    return clean


def get_resolver() -> AssetVaultSessionConnectionResolver:
    return build_production_session_resolver()


@dataclass
class Access:
    row: SessionModel
    user: dict[str, Any]
    resolver: AssetVaultSessionConnectionResolver
    readonly: bool
    db: AsyncSession

    async def check_active(self) -> None:
        s = self.row
        query = select(SessionModel.id).where(
            SessionModel.tenant_id == s.tenant_id,
            SessionModel.id == s.id,
            SessionModel.subject_id == s.subject_id,
            SessionModel.status == "active",
            SessionModel.closed_at.is_(None),
        )
        if s.jit_grant_id:
            query = query.where(
                select(JitGrantModel.id)
                .where(
                    JitGrantModel.id == s.jit_grant_id,
                    JitGrantModel.tenant_id == s.tenant_id,
                    JitGrantModel.subject_id == s.subject_id,
                    JitGrantModel.asset_id == s.asset_id,
                    JitGrantModel.account_id == s.account_id,
                    JitGrantModel.protocol == "ssh",
                    JitGrantModel.action == "session.connect",
                    JitGrantModel.status.in_(["active", "used"]),
                    JitGrantModel.expires_at > datetime.now(UTC),
                )
                .exists()
            )
        if not await self.db.scalar(query):
            raise HTTPException(409, "SESSION_CLOSED")

    @asynccontextmanager
    async def operation(self, action: str, path: str, **metadata: Any) -> AsyncIterator["Remote"]:
        s = self.row
        info = {
            "remote_path": path,
            "direction": action,
            "connector_id": s.connector_id,
            "account_id": s.account_id,
            "status": "failed",
            **metadata,
        }
        try:
            if (
                s.protocol != "ssh"
                or not has_permission(self.user.get("permissions", ()), "sessions:connect")
                or not has_any_permission(
                    self.user.get("permissions", ()), "sftp:read", "sftp:write"
                )
                or self.readonly
                and action not in ("list", "download")
            ):
                raise HTTPException(403, "SFTP_FORBIDDEN")
            await self.check_active()
            clean = normalized(path, root=action == "list")
            info["remote_path"] = clean
            spec = await self.resolver.resolve(
                ConnectorDispatchRequest(
                    session_id=s.id,
                    connector_id=s.connector_id,
                    tenant_id=s.tenant_id,
                    subject_id=s.subject_id,
                    asset_id=s.asset_id,
                    account_id=s.account_id,
                    protocol="ssh",
                )
            )
            if not spec.target or not spec.credential:
                raise HTTPException(501, "SFTP_UNAVAILABLE")
            async with (
                await SshChannel.open(
                    spec.target,
                    spec.credential,
                    jump_target=spec.jump_target,
                    jump_credential=spec.jump_credential,
                ) as channel,
                await channel.start_sftp() as client,
            ):
                remote = Remote(client, clean, info)
                await remote.check_path(clean, create=action in ("upload", "mkdir"))
                await self.check_active()
                yield remote
                if action != "download" or "sha256" in info:
                    info["status"] = "success"
        except asyncssh.SFTPPermissionDenied as exc:
            raise HTTPException(403, "SFTP_FORBIDDEN") from exc
        except asyncssh.SFTPNoSuchFile as exc:
            raise HTTPException(404, "SFTP_NOT_FOUND") from exc
        except PermissionError as exc:
            raise HTTPException(403, "SFTP_FORBIDDEN") from exc
        except (SshChannelError, asyncssh.Error, OSError) as exc:
            raise HTTPException(502, "SFTP_OPERATION_FAILED") from exc
        finally:
            await record_typed_event(
                category=AuditCategory.file_transfer,
                actor=self.user,
                payload=TypedAuditLogCreate(
                    event_type="session.file_transfer",
                    action="file." + action,
                    resource_type="asset",
                    resource_id=s.asset_id,
                    session_id=s.id,
                    metadata=info,
                ),
            )


@dataclass
class Remote:
    client: asyncssh.SFTPClient
    path: str
    info: dict[str, Any]

    @property
    def relative(self) -> str:
        return self.path[1:] or "."

    async def check_path(self, path: str, *, create: bool) -> None:
        parts = path[1:].split("/") if path != "/" else []
        for i in range(len(parts)):
            last = i == len(parts) - 1
            try:
                attrs = await self.client.lstat("/".join(parts[: i + 1]))
            except asyncssh.SFTPNoSuchFile:
                if last and create:
                    return
                raise
            if attrs.type not in (asyncssh.FILEXFER_TYPE_DIRECTORY, asyncssh.FILEXFER_TYPE_REGULAR):
                raise HTTPException(403, "SFTP_FORBIDDEN")
            if last and create:
                raise HTTPException(409, "SFTP_ALREADY_EXISTS")
            if (
                last
                and self.info["direction"] == "download"
                and attrs.type != asyncssh.FILEXFER_TYPE_REGULAR
            ):
                raise HTTPException(400, "SFTP_INVALID_PATH")


async def access(
    session_id: str,
    user: dict[str, Any] = Depends(current_login_user),
    db: AsyncSession = Depends(get_db),
    resolver: AssetVaultSessionConnectionResolver = Depends(get_resolver),
) -> Access:
    row = await load_session(db, user, session_id, owner=True)
    return Access(
        row, user, resolver, not has_permission(user.get("permissions", ()), "sftp:write"), db
    )


@router.get("/list")
async def list_files(path: str = "/", auth: Access = Depends(access)) -> Directory:
    async with auth.operation("list", path) as remote:
        entries = []
        async for item in remote.client.scandir(remote.relative):
            attrs = item.attrs
            name = item.filename
            if not isinstance(name, str):
                continue
            if (
                name in (".", "..")
                or "/" in name
                or "\\" in name
                or not name.isprintable()
                or attrs.type
                not in (asyncssh.FILEXFER_TYPE_DIRECTORY, asyncssh.FILEXFER_TYPE_REGULAR)
            ):
                continue
            entries.append(
                Entry(
                    name=name,
                    path=posixpath.join(remote.path, name),
                    is_dir=attrs.type == asyncssh.FILEXFER_TYPE_DIRECTORY,
                    size=attrs.size or 0,
                    mode=stat.filemode(attrs.permissions or 0)[1:],
                    mtime=attrs.mtime,
                )
            )
        return Directory(
            path=remote.path,
            entries=entries,
            readonly=auth.readonly,
            max_upload_bytes=settings.SFTP_MAX_TRANSFER_BYTES,
        )


@router.post("/upload")
async def upload(path: str, file: UploadFile, auth: Access = Depends(access)) -> Transfer:
    async with auth.operation("upload", path) as remote:
        limit = settings.SFTP_MAX_TRANSFER_BYTES
        if file.size is not None and file.size > limit:
            raise HTTPException(413, "FILE_TOO_LARGE")
        digest = hashlib.sha256()
        size = 0
        temp = posixpath.join(posixpath.dirname(remote.relative), ".jg-" + uuid4().hex)
        created = False
        try:
            async with remote.client.open(
                temp, "xb", attrs=asyncssh.SFTPAttrs(permissions=0o600)
            ) as out:
                created = True
                while chunk := await file.read(settings.SFTP_TRANSFER_CHUNK_BYTES):
                    size += len(chunk)
                    if size > limit:
                        raise HTTPException(413, "FILE_TOO_LARGE")
                    await auth.check_active()
                    await out.write(chunk)
                    digest.update(chunk)
            await auth.check_active()
            await remote.client.rename(temp, remote.relative)
            created = False
        finally:
            if created:
                with suppress(asyncssh.Error):
                    await remote.client.remove(temp)
        remote.info.update(size_bytes=size, sha256=digest.hexdigest())
        return Transfer(path=remote.path, size=size, sha256=digest.hexdigest())


async def download_source(
    path: str, auth: Access = Depends(access)
) -> AsyncIterator[StreamingResponse]:
    async with (
        auth.operation("download", path) as remote,
        remote.client.open(remote.relative, "rb", encoding=None) as source,
    ):
        size = (await source.stat()).size
        if size is None or size > settings.SFTP_MAX_TRANSFER_BYTES:
            raise HTTPException(413, "FILE_TOO_LARGE")

        async def chunks() -> AsyncIterator[bytes]:
            digest = hashlib.sha256()
            count = 0
            while chunk := await source.read(settings.SFTP_TRANSFER_CHUNK_BYTES):
                if not isinstance(chunk, bytes):
                    raise OSError("SFTP_BINARY_REQUIRED")
                await auth.check_active()
                count += len(chunk)
                if count > size:
                    raise OSError("SFTP_FILE_CHANGED")
                digest.update(chunk)
                yield chunk
            if count != size:
                raise OSError("SFTP_FILE_CHANGED")
            remote.info.update(size_bytes=count, sha256=digest.hexdigest())

        filename = quote(posixpath.basename(path), safe="")
        yield StreamingResponse(
            chunks(),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
                "Content-Length": str(size),
                "Cache-Control": "no-store",
            },
        )


@router.get(
    "/download",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            }
        }
    },
)
async def download(response: Any = Depends(download_source)) -> StreamingResponse:
    return cast(StreamingResponse, response)


@router.post("/mkdir")
async def mkdir(data: Path, auth: Access = Depends(access)) -> Path:
    async with auth.operation("mkdir", data.path) as remote:
        await remote.client.mkdir(remote.relative)
        return Path(path=remote.path)


@router.post("/rename")
async def rename(data: Rename, auth: Access = Depends(access)) -> Path:
    async with auth.operation("rename", data.old_path, new_path=data.new_path) as remote:
        target = normalized(data.new_path)
        await remote.check_path(target, create=True)
        await remote.client.rename(remote.relative, target[1:])
        return Path(path=target)


@router.delete("/entry", dependencies=[Depends(audit_reason, scope="function")])
async def delete(data: Delete, auth: Access = Depends(access)) -> Path:
    async with auth.operation("delete", data.path) as remote:
        if (await remote.client.lstat(remote.relative)).type == asyncssh.FILEXFER_TYPE_DIRECTORY:
            await remote.client.rmdir(remote.relative)
        else:
            await remote.client.remove(remote.relative)
        return Path(path=remote.path)
