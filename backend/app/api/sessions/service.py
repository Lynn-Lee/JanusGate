"""Session Gateway service and lifecycle state machine.

Phase 1 keeps the service in the sessions bounded context to avoid touching the
shared ORM/model owner area before persistence contracts are finalized.

E-4a 结构拆分：本文件保持既有导入路径与公开导出契约（re-export 门面），
实现按职责拆到同目录子模块——

- ``service_models``：状态枚举/迁移表/pydantic 记录与 ``PolicyDeniedError``；
- ``service_protocols``：策略/令牌/连接器/审计/JIT 客户端协议与空实现；
- ``service_helpers``：脱敏失败码、时间比较与令牌 TTL 辅助；
- ``service_policy_client``：``PolicyDecisionService`` 适配器；
- ``service_token_store``：内存/Redis 单次消费连接令牌 store；
- ``service_session_store``：内存/SQLAlchemy 会话 store；
- ``service_core``：``SessionGatewayServiceCore`` 会话生命周期与审计；
- ``service_authorization``：连接令牌签发与图形会话授权 mixin。

``SessionGatewayService`` 经线性继承组合上述 mixin，方法签名与行为不变。
"""

from __future__ import annotations

from app.api.sessions.service_authorization import SessionAuthorizationMixin
from app.api.sessions.service_core import SessionGatewayServiceCore
from app.api.sessions.service_helpers import (
    _comparable_datetime,
    _connection_token_ttl,
    _enum_value,
    _public_session_failure,
    logger,
)
from app.api.sessions.service_models import (
    ALLOWED_TRANSITIONS,
    EMPTY_ID,
    ConnectionToken,
    ConnectionTokenIssue,
    ConnectorDispatchRequest,
    JitGrantSessionBinding,
    PolicyDeniedError,
    SessionRecord,
    SessionStatus,
)
from app.api.sessions.service_policy_client import PolicyDecisionServiceClient
from app.api.sessions.service_protocols import (
    AuditSink,
    ConnectionTokenStore,
    ConnectorScheduler,
    DenyAllPolicyClient,
    EmptyConnectionTokenStore,
    JitGrantClient,
    NoopAuditSink,
    NoopConnectorScheduler,
    NoopJitGrantClient,
    PolicyDecisionClient,
    RedisConnectionTokenClient,
    SessionStore,
)
from app.api.sessions.service_session_store import (
    InMemorySessionStore,
    SqlAlchemySessionStore,
    _session_as_utc,
    _session_to_model,
    _session_to_record,
    _session_utc,
)
from app.api.sessions.service_token_store import (
    InMemoryConnectionTokenStore,
    RedisConnectionTokenStore,
)

__all__ = [
    "ALLOWED_TRANSITIONS",
    "EMPTY_ID",
    "AuditSink",
    "ConnectionToken",
    "ConnectionTokenIssue",
    "ConnectionTokenStore",
    "ConnectorDispatchRequest",
    "ConnectorScheduler",
    "DenyAllPolicyClient",
    "EmptyConnectionTokenStore",
    "InMemoryConnectionTokenStore",
    "InMemorySessionStore",
    "JitGrantClient",
    "JitGrantSessionBinding",
    "NoopAuditSink",
    "NoopConnectorScheduler",
    "NoopJitGrantClient",
    "PolicyDecisionClient",
    "PolicyDecisionServiceClient",
    "PolicyDeniedError",
    "RedisConnectionTokenClient",
    "RedisConnectionTokenStore",
    "SessionAuthorizationMixin",
    "SessionGatewayService",
    "SessionGatewayServiceCore",
    "SessionRecord",
    "SessionStatus",
    "SessionStore",
    "SqlAlchemySessionStore",
    "_comparable_datetime",
    "_connection_token_ttl",
    "_enum_value",
    "_public_session_failure",
    "_session_as_utc",
    "_session_to_model",
    "_session_to_record",
    "_session_utc",
    "logger",
]


class SessionGatewayService(SessionAuthorizationMixin):
    """组合生命周期核心与授权 mixin 的完整会话网关服务（行为与拆分前一致）。"""
