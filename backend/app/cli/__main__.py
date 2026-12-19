"""``python -m app.cli``：运维命令行入口。

``create-admin`` 创建初始系统管理员（A-2）。口令来源按优先级：
``--password``（会留在 shell 历史与进程列表，不推荐）→ 环境变量
``JANUSGATE_ADMIN_PASSWORD`` → 标准输入（交互终端用无回显 getpass，管道读一行）。
``verify-audit-chain`` 只读校验租户审计链与锚定一致性（C-3），异常退出码 1。
``rotate-field-encryption`` 把存量字段密文重加密到当前 active key（C-4），
``--dry-run`` 只统计，存在失败行退出码 1。
容器内执行示例：``docker compose exec -T backend python -m app.cli create-admin ...``。
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import os
import sys
from collections.abc import Mapping
from typing import TextIO

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.audits.chain_verification import ChainVerificationReport
from app.cli.bootstrap import BootstrapResult, bootstrap_admin
from app.cli.chain_verify import format_report, verify_audit_chain
from app.cli.field_rotation import (
    DEFAULT_BATCH_SIZE,
    FieldRotationReport,
    rotate_field_encryption,
)
from app.cli.field_rotation import (
    format_report as format_rotation_report,
)
from app.core.database import AsyncSessionLocal, database_engines

logger = logging.getLogger(__name__)

PASSWORD_ENV_VAR = "JANUSGATE_ADMIN_PASSWORD"  # nosec B105 - 环境变量名常量，非口令


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli", description="JanusGate 运维命令行"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-admin", help="创建首个系统管理员（重复执行幂等）")
    create.add_argument("--username", required=True, help="管理员用户名（≤30 字符）")
    create.add_argument("--email", default="", help="邮箱（可选）")
    create.add_argument("--tenant-id", default="default", help="租户 id，默认 default")
    create.add_argument(
        "--password",
        default=None,
        help=(
            "显式口令。会留在 shell 历史与进程列表中，"
            f"建议改用环境变量 {PASSWORD_ENV_VAR} 或标准输入"
        ),
    )
    verify = sub.add_parser(
        "verify-audit-chain", help="只读校验租户审计链与锚定一致性（C-3）"
    )
    verify.add_argument("--tenant-id", required=True, help="要校验的租户 id")
    rotate = sub.add_parser(
        "rotate-field-encryption",
        help="把存量字段密文重加密到当前 active key（C-4，重复执行无副作用）",
    )
    rotate.add_argument(
        "--dry-run", action="store_true", help="只统计将重加密的行数，不写库"
    )
    rotate.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"每批扫描行数（默认 {DEFAULT_BATCH_SIZE}，最小 1）",
    )
    return parser


def resolve_password(
    args: argparse.Namespace, *, env: Mapping[str, str], stdin: TextIO
) -> str | None:
    if args.password:
        sys.stderr.write(
            "提示：--password 会留在 shell 历史与进程列表中，建议改用环境变量或标准输入。\n"
        )
        return str(args.password)
    env_password = env.get(PASSWORD_ENV_VAR, "")
    if env_password:
        return env_password
    if stdin.isatty():
        return getpass.getpass("请输入管理员口令: ") or None
    line = stdin.readline()
    return line.rstrip("\r\n") or None


async def _run(
    args: argparse.Namespace, *, session_factory: async_sessionmaker[AsyncSession]
) -> BootstrapResult:
    password = resolve_password(args, env=os.environ, stdin=sys.stdin)
    try:
        async with session_factory() as db:
            return await bootstrap_admin(
                db,
                username=args.username,
                password=password,
                email=args.email,
                tenant_id=args.tenant_id,
            )
    finally:
        await database_engines.writer.dispose()
        if database_engines.reader is not database_engines.writer:
            await database_engines.reader.dispose()


async def _run_verify(
    args: argparse.Namespace, *, session_factory: async_sessionmaker[AsyncSession]
) -> ChainVerificationReport:
    try:
        return await verify_audit_chain(session_factory, tenant_id=args.tenant_id)
    finally:
        await database_engines.writer.dispose()
        if database_engines.reader is not database_engines.writer:
            await database_engines.reader.dispose()


def _main_verify(args: argparse.Namespace) -> int:
    try:
        report = asyncio.run(_run_verify(args, session_factory=AsyncSessionLocal))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        # 异常原文可能含连接串，只输出异常类名。
        logger.error("verify-audit-chain failed: %s", type(exc).__name__)
        sys.stderr.write(f"校验失败：{type(exc).__name__}\n")
        return 1
    sys.stdout.write(format_report(report) + "\n")
    return 0 if report.ok else 1


async def _run_rotate(
    args: argparse.Namespace, *, session_factory: async_sessionmaker[AsyncSession]
) -> FieldRotationReport:
    try:
        return await rotate_field_encryption(
            session_factory, dry_run=bool(args.dry_run), batch_size=int(args.batch_size)
        )
    finally:
        await database_engines.writer.dispose()
        if database_engines.reader is not database_engines.writer:
            await database_engines.reader.dispose()


def _main_rotate(args: argparse.Namespace) -> int:
    if int(args.batch_size) < 1:
        sys.stderr.write("--batch-size 必须不小于 1\n")
        return 1
    try:
        report = asyncio.run(_run_rotate(args, session_factory=AsyncSessionLocal))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        # 异常原文可能含连接串或密文，只输出异常类名。
        logger.error("rotate-field-encryption failed: %s", type(exc).__name__)
        sys.stderr.write(f"重加密失败：{type(exc).__name__}\n")
        return 1
    sys.stdout.write(format_rotation_report(report) + "\n")
    return 0 if report.ok else 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "verify-audit-chain":
        return _main_verify(args)
    if args.command == "rotate-field-encryption":
        return _main_rotate(args)
    try:
        result = asyncio.run(_run(args, session_factory=AsyncSessionLocal))
    except ValueError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        # 异常原文可能含连接串或口令，只输出异常类名。
        logger.error("create-admin failed: %s", type(exc).__name__)
        sys.stderr.write(f"创建失败：{type(exc).__name__}\n")
        return 1
    if result.status == "created":
        sys.stdout.write(
            f"已创建管理员 {result.username}（租户 {result.tenant_id}，角色 system_admin）\n"
        )
    else:
        sys.stdout.write(
            f"管理员 {result.username} 已存在（租户 {result.tenant_id}），未修改密码或权限\n"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())