"""``python -m app.worker``。

根文件系统只读时，心跳和 Ansible runtime 都必须落在 ``/tmp`` 下。
路径不合格时以退出码 1 结束，不创建其它目录。
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from app.core.config import settings
from app.core.redis import create_redis_client
from app.services.automation_worker import (
    DEFAULT_HEARTBEAT_FILE,
    AutomationWorker,
    container_writable_root,
    default_consumer_name,
)
from app.worker.assembly import build_automation_handlers
from app.worker.redis_stream import RedisStreamAdapter

logger = logging.getLogger(__name__)


def ensure_worker_write_roots(*, heartbeat_file: Path, ansible_runtime_root: Path) -> None:
    """拒绝把心跳或 Ansible runtime 放到 ``/tmp`` 以外。

    失败时抛出 ValueError，消息只说明哪一个配置不合格，不含密钥或连接串。
    """

    for label, path in (
        ("WORKER_HEARTBEAT_FILE", heartbeat_file),
        ("ANSIBLE_RUNTIME_ROOT", ansible_runtime_root),
    ):
        if not _is_under_tmp(path):
            raise ValueError(f"{label} must stay under /tmp")


def _is_under_tmp(path: Path) -> bool:
    tmp = container_writable_root().resolve()
    resolved = path.resolve()
    return resolved == tmp or resolved.is_relative_to(tmp)


async def _run(heartbeat: Path) -> None:
    redis = create_redis_client()
    worker = AutomationWorker(
        redis=RedisStreamAdapter(redis),
        handlers=build_automation_handlers(),
        consumer_name=default_consumer_name(),
        heartbeat_path=heartbeat,
    )
    try:
        await worker.serve()
    finally:
        await redis.aclose()


def main() -> None:
    """启动消费循环。写路径不在 /tmp 时退出码为 1。"""

    heartbeat = Path(os.environ.get("WORKER_HEARTBEAT_FILE", DEFAULT_HEARTBEAT_FILE))
    try:
        ensure_worker_write_roots(
            heartbeat_file=heartbeat,
            ansible_runtime_root=Path(settings.ANSIBLE_RUNTIME_ROOT),
        )
    except ValueError as exc:
        logger.error("%s", exc)
        raise SystemExit(1) from exc
    asyncio.run(_run(heartbeat))


if __name__ == "__main__":
    main()
