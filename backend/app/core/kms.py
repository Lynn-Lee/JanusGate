"""Bound SDK networking after the awaiting coroutine times out."""

from typing import Any


def sdk_config(timeout: float) -> Any:
    from botocore.config import Config

    return Config(connect_timeout=timeout, read_timeout=timeout, retries={"total_max_attempts": 1})
