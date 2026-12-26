"""命令事件的风险元数据，按命令过滤策略使用的同一套分析推导。

``session_command_events`` 没有风险列，存量与新记录都在读取时推导。网关拒绝执行的命令
以固定标记落库；经 ``/commands`` 上报时被拒绝的命令不落库，只在审计账本里。
"""

from typing import Literal

from app.policy.command_normalization import DB_PROTOCOLS, analyze_command

RiskLevel = Literal["low", "medium", "high"]

DENIED_MARKER = "[denied]"
_DENIED_EXIT_CODE = 126


def is_blocked(command: str, output_excerpt: str, exit_code: int | None) -> bool:
    """交互行模式把命令和输出都写成标记；原生 SSH exec 保留命令并记退出码 126。"""

    return output_excerpt == DENIED_MARKER and (
        command == DENIED_MARKER or exit_code == _DENIED_EXIT_CODE
    )


def risk_level(command: str, *, blocked: bool, protocol: str = "") -> RiskLevel:
    """被拦截或命中高危类别为 high；无法解析为 medium；其余为 low。"""

    if blocked:
        return "high"
    analysis = analyze_command(command, sql_mode=protocol.lower() in DB_PROTOCOLS)
    if analysis.failure_reason:
        return "medium"
    return "high" if any(segment.high_risk for segment in analysis.segments) else "low"
