"""Bound both streams independently. Always drain the pipe to avoid blocking the child."""

import asyncio
import re
from dataclasses import dataclass

from app.services.safe_exception import redact_sensitive_text

_LIMIT = 65_536
_SENSITIVE = re.compile(
    r"(?im)^.*(?:passw(?:or)?d|secret|token|private[_ -]?key|api[_ -]?key|authorization|"
    r"cookie|credential|vault_password|bearer\s).*$"
)


@dataclass(frozen=True, repr=False)
class JobOutput:
    exit_code: int
    stdout: str = ""
    stderr: str = ""


class JobExecutionError(ValueError):
    def __init__(self, code: str, output: JobOutput) -> None:
        super().__init__(code)
        self.output = output


async def read_output(stream: asyncio.StreamReader | None) -> str:
    if stream is None:
        return ""
    buffer = bytearray()
    while chunk := await stream.read(16384):
        buffer.extend(chunk[: max(0, _LIMIT + 1 - len(buffer))])
    text = buffer[:_LIMIT].decode(errors="replace").replace("\x00", "")
    text = _SENSITIVE.sub("[redacted]", redact_sensitive_text(text))
    if len(buffer) <= _LIMIT:
        return text[:_LIMIT]
    marker = "\n[truncated]"
    if "\n" in text:
        text = text.rpartition("\n")[0]
    return text.encode()[:_LIMIT - len(marker)].decode(errors="ignore") + marker


def checked_output(result: JobOutput | int, code: str) -> JobOutput:
    output = result if isinstance(result, JobOutput) else JobOutput(result)
    if output.exit_code:
        raise JobExecutionError(code, output)
    return output
