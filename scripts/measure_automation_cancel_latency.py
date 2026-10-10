"""测量在途作业从触发到停下、再到进程退出的耗时。

三种触发：SIGTERM、续约失败（XCLAIM JUSTID 为空）、作业级超时。
四类作业：playbook 子进程、SSH run_command、SFTP 读、卡在 Postgres advisory lock 上的查询。

子进程模式：``--child KIND TRIGGER STAMP``。父进程汇总最大样本。
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

KINDS = ("playbook", "ssh", "sftp", "db")
TRIGGERS = ("sigterm", "renew", "timeout")
DB_URL = os.environ.get(
    "CANCEL_MEASURE_DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/postgres",
)
LOCK_KEY = 842160
JOB_TIMEOUT_SECONDS = 0.25
SAMPLES = 2


class _Redis:
    def __init__(self, *, claim_empty: bool, stamp: Path) -> None:
        self.claim_empty = claim_empty
        self.stamp = stamp
        self._triggered = False

    def mark(self, name: str) -> None:
        current: dict[str, int] = {}
        if self.stamp.exists():
            current = json.loads(self.stamp.read_text(encoding="utf-8"))
        current[name] = time.time_ns()
        self.stamp.write_text(json.dumps(current), encoding="utf-8")

    async def xadd(self, name: str, fields: dict[str, str], **kwargs: object) -> str:
        del name, fields, kwargs
        return "1-0"

    async def xgroup_create(self, *args: object, **kwargs: object) -> None:
        del args, kwargs

    async def xreadgroup(self, *args: object, **kwargs: object) -> list[object]:
        block = int(kwargs.get("block") or 50)
        await asyncio.sleep(block / 1000)
        return []

    async def xautoclaim(self, *args: object, **kwargs: object) -> list[object]:
        del args, kwargs
        return []

    async def xclaim(self, *args: object, **kwargs: object) -> list[str]:
        message_ids = args[4]
        assert isinstance(message_ids, list)
        if self.claim_empty:
            if not self._triggered:
                self._triggered = True
                self.mark("trigger")
            return []
        return [str(item) for item in message_ids]

    async def times_delivered(self, *args: object, **kwargs: object) -> int:
        del args, kwargs
        return 1

    async def xack(self, *args: object, **kwargs: object) -> int:
        del args, kwargs
        return 1

    async def xlen(self, name: str) -> int:
        del name
        return 0

    async def xinfo_consumers(self, *args: object, **kwargs: object) -> list[object]:
        del args, kwargs
        return []

    async def xgroup_delconsumer(self, *args: object, **kwargs: object) -> int:
        del args, kwargs
        return 0


class _Prepared:
    def __init__(self, block, cleanup) -> None:  # type: ignore[no-untyped-def]
        self.block = block
        self.cleanup = cleanup


async def _prepare(kind: str) -> _Prepared:
    if kind == "playbook":
        from app.services.ansible_playbook import AnsibleProcessLimits, _run_ansible_command

        async def _block() -> None:
            await _run_ansible_command(
                ["sleep", "120"],
                cwd=Path(tempfile.gettempdir()),
                env=dict(os.environ),
                process_limits=AnsibleProcessLimits(),
            )

        async def _cleanup() -> None:
            return None

        return _Prepared(_block, _cleanup)

    if kind == "db":
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine

        holder = create_async_engine(DB_URL)
        waiter = create_async_engine(DB_URL)
        hold = await holder.connect()
        await hold.execute(text(f"SELECT pg_advisory_lock({LOCK_KEY})"))

        async def _block() -> None:
            async with waiter.connect() as conn:
                await conn.execute(text("SET lock_timeout = 5000"))
                await conn.execute(text(f"SELECT pg_advisory_lock({LOCK_KEY})"))

        async def _cleanup() -> None:
            await hold.close()
            await holder.dispose()
            await waiter.dispose()

        return _Prepared(_block, _cleanup)

    import asyncssh

    from app.connectors.ssh_channel import SshChannel, SshCredential, SshTarget

    host_key = asyncssh.generate_private_key("ssh-ed25519")
    client_key = asyncssh.generate_private_key("ssh-ed25519")
    authorized = asyncssh.import_authorized_keys(client_key.export_public_key().decode())

    async def _hang(process: asyncssh.SSHServerProcess) -> None:
        await asyncio.sleep(120)
        process.exit(0)

    class _HangSFTP(asyncssh.SFTPServer):
        def open(self, path: bytes, pflags: int, attrs: object) -> object:
            del path, pflags, attrs
            return object()

        def fstat(self, file_obj: object) -> asyncssh.SFTPAttrs:
            del file_obj
            # 客户端 read() 先 fstat 再发 READ。没有 size 时读请求根本不会发出。
            return asyncssh.SFTPAttrs(size=64)

        async def read(self, file_obj: object, offset: int, size: int) -> bytes:
            del file_obj, offset
            await asyncio.sleep(120)
            return b"x" * size

        def close(self, file_obj: object) -> None:
            del file_obj

    options: dict[str, object] = {
        "server_host_keys": [host_key],
        "authorized_client_keys": authorized,
    }
    if kind == "sftp":
        options["sftp_factory"] = _HangSFTP
    else:
        options["process_factory"] = _hang
    acceptor = await asyncssh.listen("127.0.0.1", 0, **options)
    target = SshTarget(
        host="127.0.0.1",
        port=acceptor.get_port(),
        username="janus",
        trusted_host_key=host_key.export_public_key().decode().strip(),
    )
    credential = SshCredential(private_key=client_key.export_private_key())
    channel = await SshChannel.open(target, credential)

    async def _block_ssh() -> None:
        class _Sink:
            async def emit(self, event: object) -> None:
                del event

        await channel.run_command("sleep 120", _Sink(), sequence=0, timeout=30)

    async def _block_sftp() -> None:
        from app.services.account_push import _await_sftp, _read_text_if_exists

        sftp = await channel.start_sftp()
        await _await_sftp(
            _read_text_if_exists(sftp, ".ssh/authorized_keys"),
            timeout=30,
            channel=channel,
        )

    async def _cleanup() -> None:
        channel.abort()
        acceptor.close()
        await acceptor.wait_closed()

    return _Prepared(_block_sftp if kind == "sftp" else _block_ssh, _cleanup)


async def _child(kind: str, trigger: str, stamp: Path) -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.core.database import Base
    from app.services.automation_worker import AutomationWorker

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    redis = _Redis(claim_empty=trigger == "renew", stamp=stamp)
    ready = asyncio.Event()
    prepared = await _prepare(kind)

    async def handler(**kwargs: object) -> None:
        del kwargs
        if trigger == "timeout":
            redis.mark("handler_entered")
        ready.set()
        print("READY", flush=True)
        try:
            await prepared.block()
        finally:
            redis.mark("stopped")
            worker.request_stop()
            await prepared.cleanup()

    worker = AutomationWorker(
        redis=redis,  # type: ignore[arg-type]
        handlers={"asset.scan": handler},
        consumer_name="measure-1",
        session_factory=factory,
        max_loop_interval_seconds=0.05,
        shutdown_grace_seconds=45,
        renew_safety_seconds=300,
        job_timeout_seconds=JOB_TIMEOUT_SECONDS if trigger == "timeout" else 300,
        heartbeat_path=None,
    )
    redis.new_messages = True  # type: ignore[attr-defined]

    async def xreadgroup(*args: object, **kwargs: object) -> list[object]:
        if getattr(redis, "_delivered", False):
            block = int(kwargs.get("block") or 50)
            await asyncio.sleep(block / 1000)
            return []
        redis._delivered = True  # type: ignore[attr-defined]
        return [
            (
                "jobs",
                [
                    (
                        "7-0",
                        {
                            "tenant_id": "tenant-a",
                            "job_type": "asset.scan",
                            "requested_by": "measure",
                            "payload_json": "{}",
                            "payload_format": "json",
                        },
                    )
                ],
            )
        ]

    redis.xreadgroup = xreadgroup  # type: ignore[method-assign]
    if trigger == "timeout":
        redis.mark("entered_timeout_window")

    serve = asyncio.create_task(worker.serve())
    await ready.wait()
    await serve
    await engine.dispose()
    current = asyncio.current_task()
    leftovers = [task for task in asyncio.all_tasks() if task is not current and not task.done()]
    for task in leftovers:
        task.cancel()
    if leftovers:
        await asyncio.gather(*leftovers, return_exceptions=True)


def _run_child(kind: str, trigger: str) -> dict[str, float]:
    stamp = Path(tempfile.mkstemp(prefix="cancel-", suffix=".json")[1])
    stamp.write_text("{}", encoding="utf-8")
    env = dict(os.environ)
    env.setdefault("SECRET_KEY", "x" * 32)
    proc = subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--child",
            kind,
            trigger,
            str(stamp),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        cwd=str(BACKEND),
        env=env,
    )
    assert proc.stdout is not None
    ready = proc.stdout.readline()
    if ready.strip() != b"READY":
        err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
        proc.kill()
        raise RuntimeError(f"{kind}/{trigger} did not become ready: {ready!r} {err}")
    trigger_ns: int | None = None
    if trigger == "sigterm":
        time.sleep(0.2)
        trigger_ns = time.time_ns()
        os.kill(proc.pid, signal.SIGTERM)
    elif trigger == "timeout":
        deadline = time.time() + 15
        while time.time() < deadline and proc.poll() is None:
            data = json.loads(stamp.read_text(encoding="utf-8"))
            if "handler_entered" in data:
                trigger_ns = int(data["handler_entered"]) + int(JOB_TIMEOUT_SECONDS * 1_000_000_000)
                break
            time.sleep(0.01)
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)
        raise RuntimeError(f"{kind}/{trigger} exceeded 20s") from None
    exit_ns = time.time_ns()
    data = json.loads(stamp.read_text(encoding="utf-8"))
    if trigger == "renew":
        trigger_ns = int(data["trigger"])
    if trigger_ns is None:
        raise RuntimeError(f"{kind}/{trigger} missing trigger stamp: {data}")
    stopped = int(data["stopped"])
    stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
    if proc.returncode not in (0, -signal.SIGTERM, 128 + signal.SIGTERM):
        # serve 正常返回时期望 0。SIGTERM 由 worker 接住，不应当是被信号杀死的退出码。
        if proc.returncode != 0:
            raise RuntimeError(f"{kind}/{trigger} exit {proc.returncode}: {stderr[-2000:]}")
    return {
        "job_stop_ms": (stopped - trigger_ns) / 1_000_000,
        "process_exit_ms": (exit_ns - trigger_ns) / 1_000_000,
        "returncode": float(proc.returncode),
    }


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        asyncio.run(_child(sys.argv[2], sys.argv[3], Path(sys.argv[4])))
        return
    results: dict[str, dict[str, dict[str, float]]] = {}
    for kind in KINDS:
        results[kind] = {}
        for trigger in TRIGGERS:
            samples = [_run_child(kind, trigger) for _ in range(SAMPLES)]
            job = max(sample["job_stop_ms"] for sample in samples)
            exit_ms = max(sample["process_exit_ms"] for sample in samples)
            results[kind][trigger] = {
                "job_stop_ms_max": round(job, 2),
                "process_exit_ms_max": round(exit_ms, 2),
                "samples": samples,
            }
            print(f"{kind:10} {trigger:8} stop={job:.2f}ms exit={exit_ms:.2f}ms", flush=True)
    out = Path("/opt/cursor/artifacts/cancel-latency.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
