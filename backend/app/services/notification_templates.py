"""E-5a 通知消息模板：白名单变量渲染与投递路径接入。

只做受限占位符替换（``{{ var }}``），不引入模板引擎、不执行任何表达式/代码。
占位符不在白名单、语法畸形或含模板引擎定界符时，写入期校验拒绝
（``NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER``）；渲染期失败抛
``NOTIFICATION_TEMPLATE_RENDER_FAILED``，调用方回退既有 payload 行为。
渲染输入是已脱敏 payload，输出再经一次脱敏并截断到长度上限。
"""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.webhook import NotificationTemplate
from app.services.notification_channels import (
    TEMPLATE_PAYLOAD_KEY,
    parse_event_types,
    redact_notification_payload,
)

# 明确白名单：只允许事件元数据与资源标识类变量，禁止任何密钥/凭据类字段。
TEMPLATE_VARIABLES: frozenset[str] = frozenset(
    {"event_type", "tenant_id", "resource_name", "resource_id", "actor_username"}
)
TEMPLATE_WILDCARD = "*"
TEMPLATE_TITLE_MAX_LENGTH = 240
TEMPLATE_BODY_MAX_LENGTH = 4000

_PLACEHOLDER = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_PLACEHOLDER_NAME = re.compile(r"^\s*([a-z_]+)\s*$")
_ENGINE_DELIMITERS = ("{%", "%}", "{#", "#}")


class NotificationTemplateError(ValueError):
    """模板校验/渲染失败。``code`` 为稳定业务错误码，不含模板内容或 payload。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def validate_template_content(*contents: str) -> None:
    """校验模板内容只含白名单占位符。失败抛 ``NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER``。

    拒绝：非白名单变量名、表达式/属性访问（如 ``{{ a.b }}``/``{{ a() }}``）、
    模板引擎定界符（``{% %}``/``{# #}``）、未闭合或嵌套的 ``{{``/``}}``。
    """

    for content in contents:
        for delimiter in _ENGINE_DELIMITERS:
            if delimiter in content:
                raise NotificationTemplateError("NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER")
        remainder = _PLACEHOLDER.sub("", content)
        if "{{" in remainder or "}}" in remainder:
            raise NotificationTemplateError("NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER")
        for match in _PLACEHOLDER.finditer(content):
            name = _PLACEHOLDER_NAME.match(match.group(1))
            if name is None or name.group(1) not in TEMPLATE_VARIABLES:
                raise NotificationTemplateError("NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER")


def template_matches(
    template: NotificationTemplate, *, event_type: str, channel_type: str
) -> bool:
    """事件类型与渠道都命中（``*`` 通配）才算匹配。"""

    event_types = parse_event_types(template.event_types_json)
    channel_types = parse_event_types(template.channel_types_json)
    event_hit = TEMPLATE_WILDCARD in event_types or event_type in event_types
    channel_hit = TEMPLATE_WILDCARD in channel_types or channel_type in channel_types
    return event_hit and channel_hit


def render_template_content(
    *, title_template: str, body_template: str, event_type: str, tenant_id: str, payload: dict[str, Any]
) -> tuple[str, str]:
    """按白名单替换占位符。缺失变量替换为空串；非法占位抛稳定码。

    变量取值只来自事件元数据与已脱敏 payload 的白名单键；替换值再经
    ``redact_notification_payload`` 脱敏，输出截断到标题/正文长度上限。
    """

    validate_template_content(title_template, body_template)
    values: dict[str, str] = {"event_type": event_type, "tenant_id": tenant_id}
    for variable in TEMPLATE_VARIABLES:
        if variable in values:
            continue
        raw = payload.get(variable)
        if raw is None or isinstance(raw, (dict, list)):
            values[variable] = ""
        else:
            values[variable] = str(redact_notification_payload(str(raw)))

    def _substitute(match: re.Match[str]) -> str:
        name = _PLACEHOLDER_NAME.match(match.group(1))
        if name is None or name.group(1) not in TEMPLATE_VARIABLES:
            raise NotificationTemplateError("NOTIFICATION_TEMPLATE_RENDER_FAILED")
        return values[name.group(1)]

    try:
        title = _PLACEHOLDER.sub(_substitute, title_template)
        body = _PLACEHOLDER.sub(_substitute, body_template)
    except NotificationTemplateError:
        raise
    except (TypeError, ValueError) as exc:
        raise NotificationTemplateError("NOTIFICATION_TEMPLATE_RENDER_FAILED") from exc
    return title[:TEMPLATE_TITLE_MAX_LENGTH], body[:TEMPLATE_BODY_MAX_LENGTH]


async def find_matching_template(
    *, db: AsyncSession, tenant_id: str, event_type: str, channel_type: str
) -> NotificationTemplate | None:
    """在当前租户 active 模板中找匹配项；多个命中取 id 最小（确定性）。

    查询失败不在此处吞掉；无匹配返回 None，调用方保持既有 payload 行为。
    """

    result = await db.execute(
        select(NotificationTemplate)
        .where(
            NotificationTemplate.tenant_id == tenant_id,
            NotificationTemplate.status == "active",
        )
        .order_by(NotificationTemplate.id)
    )
    for template in result.scalars().all():
        if template_matches(template, event_type=event_type, channel_type=channel_type):
            return template
    return None


async def apply_notification_template(
    *,
    db: AsyncSession,
    tenant_id: str,
    event_type: str,
    channel_type: str,
    redacted_payload: dict[str, Any],
) -> dict[str, Any]:
    """命中模板时把渲染结果挂到 payload 保留键；未命中/渲染失败原样返回。

    入参必须是已脱敏 payload。渲染失败（含模板被绕过写入非法占位）回退
    既有 payload 行为，不阻断投递、不回显模板内容。
    """

    template = await find_matching_template(
        db=db, tenant_id=tenant_id, event_type=event_type, channel_type=channel_type
    )
    if template is None:
        return redacted_payload
    try:
        title, body = render_template_content(
            title_template=template.title_template,
            body_template=template.body_template,
            event_type=event_type,
            tenant_id=tenant_id,
            payload=redacted_payload,
        )
    except NotificationTemplateError:
        return redacted_payload
    return {
        **redacted_payload,
        TEMPLATE_PAYLOAD_KEY: {"template_id": template.id, "title": title, "body": body},
    }