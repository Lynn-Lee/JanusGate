"""C-4 运维 CLI：字段加密密钥轮换与存量重加密。

``python -m app.cli rotate-field-encryption [--dry-run] [--batch-size N]``。
按主键分批扫描全部字段加密列，把 legacy（无前缀）与旧 key 密文用当前 active key
重加密；已是 active key 的密文跳过，因此重复执行无副作用。

失败时：单行解密/加密失败只计失败数与稳定码，原值不改写；批内成功行照常提交，
提交失败整批回滚（原值保持）。密钥环非法时立即失败，不扫描。输出只含表名/列名、
计数与稳定码，不含密文、明文、密钥材料或 key_id。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import Column, CursorResult, Table, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import Base
from app.core.field_encryption import (
    FieldEncryptionError,
    ciphertext_key_id,
    current_keyring,
    decrypt_field,
    encrypt_field,
    needs_reencryption,
)
from app.models.oauth2 import OAuth2Provider
from app.models.oidc import OidcProvider
from app.models.radius import RadiusProvider
from app.models.user import User
from app.models.webhook import WebhookEndpoint

DEFAULT_BATCH_SIZE = 200


@dataclass(frozen=True)
class EncryptedColumn:
    """一个字段加密列。``label`` 是报告里唯一允许出现的标识（表名.列名）。"""

    label: str
    table: Table
    column: Column[Any]


def _encrypted_column(model: type[Base], column_name: str) -> EncryptedColumn:
    """按模型取表与列，报告标识用 ``表名.列名``（不含任何值）。"""

    table = cast(Table, model.__table__)
    return EncryptedColumn(f"{table.name}.{column_name}", table, table.c[column_name])


# 全部使用 encrypt_field/decrypt_field 的列。vault 的 encrypted_data_key 走 KMS
# envelope（不是字段加密），不在本命令范围内。
ENCRYPTED_COLUMNS: tuple[EncryptedColumn, ...] = (
    _encrypted_column(User, "totp_secret"),
    _encrypted_column(OidcProvider, "client_secret_encrypted"),
    _encrypted_column(OAuth2Provider, "client_secret_encrypted"),
    _encrypted_column(RadiusProvider, "secret_encrypted"),
    _encrypted_column(WebhookEndpoint, "credential_encrypted"),
)


@dataclass
class ColumnRotationResult:
    """单列重加密计数。``rotated`` 在 dry-run 下表示「将重加密」的行数。"""

    column: str
    scanned: int = 0
    already_current: int = 0
    rotated: int = 0
    unversioned: int = 0
    conflicted: int = 0
    failed: int = 0
    failure_codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class FieldRotationReport:
    """整次重加密结果。``ok`` 为 True 当且仅当没有任何行失败。"""

    dry_run: bool
    columns: tuple[ColumnRotationResult, ...]

    @property
    def ok(self) -> bool:
        return all(item.failed == 0 for item in self.columns)

    @property
    def total_scanned(self) -> int:
        return sum(item.scanned for item in self.columns)

    @property
    def total_rotated(self) -> int:
        return sum(item.rotated for item in self.columns)

    @property
    def total_failed(self) -> int:
        return sum(item.failed for item in self.columns)


async def rotate_field_encryption(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    dry_run: bool = False,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> FieldRotationReport:
    """分批把存量密文重加密到当前 active key；dry-run 只统计不写库。

    密钥环非法抛 :class:`FieldEncryptionError`；``batch_size`` 小于 1 抛 ValueError。
    单行解密失败只计数并保留原值；数据库错误向上抛出，由调用方回滚/退出。
    """

    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")
    active_key_id = current_keyring().active_key_id
    results: list[ColumnRotationResult] = []
    async with session_factory() as db:
        for target in ENCRYPTED_COLUMNS:
            result = ColumnRotationResult(column=target.label)
            codes: set[str] = set()
            # users 主键是整数，provider 表主键是字符串：按各自类型做 keyset 分页。
            last_id: Any = None
            while True:
                statement = (
                    select(target.table.c.id, target.column)
                    .where(target.column.is_not(None), target.column != "")
                    .order_by(target.table.c.id)
                    .limit(batch_size)
                )
                if last_id is not None:
                    statement = statement.where(target.table.c.id > last_id)
                rows = (await db.execute(statement)).all()
                if not rows:
                    break
                if not dry_run:
                    # 先结束只读事务，避免整批写入期间持着旧快照（乐观守卫才有效）。
                    await db.commit()
                for row in rows:
                    row_id = row[0]
                    last_id = row_id
                    value = cast(str, row[1])
                    result.scanned += 1
                    if ciphertext_key_id(value) is None:
                        result.unversioned += 1
                    if not needs_reencryption(value, active_key_id=active_key_id):
                        result.already_current += 1
                        continue
                    try:
                        rewritten = encrypt_field(decrypt_field(value))
                    except FieldEncryptionError as exc:
                        result.failed += 1
                        codes.add(exc.code)
                        continue
                    if dry_run:
                        result.rotated += 1
                        continue
                    updated = cast(
                        CursorResult[Any],
                        await db.execute(
                            update(target.table)
                            .where(target.table.c.id == row_id, target.column == value)
                            .values({target.column.name: rewritten})
                        ),
                    )
                    if updated.rowcount == 0:
                        # 扫描后值被并发改写：不覆盖，留给下一轮。
                        result.conflicted += 1
                    else:
                        result.rotated += 1
                if not dry_run:
                    await db.commit()
            result.failure_codes = tuple(sorted(codes))
            results.append(result)
    return FieldRotationReport(dry_run=dry_run, columns=tuple(results))


def format_report(report: FieldRotationReport) -> str:
    """把重加密结果渲染为运维可读文本（仅表名/列名、计数与稳定码）。"""

    mode = "dry-run（只统计，不写库）" if report.dry_run else "已写库"
    lines = [
        f"字段加密重加密：{mode}",
        f"合计 scanned={report.total_scanned} rotated={report.total_rotated} "
        f"failed={report.total_failed}",
    ]
    for item in report.columns:
        lines.append(
            f"{item.column} scanned={item.scanned} current={item.already_current} "
            f"rotated={item.rotated} unversioned={item.unversioned} "
            f"conflicted={item.conflicted} failed={item.failed}"
        )
        if item.failure_codes:
            lines.append("  失败码：" + " ".join(item.failure_codes))
    lines.append("结果：" + ("通过" if report.ok else "存在失败行（原值未改写）"))
    return "\n".join(lines)