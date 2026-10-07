"""Login request / asset login review TicketFlow helpers and 8h allow grants."""
from __future__ import annotations

from typing import Any

LOGIN_REQUEST_ACTION = "login.review"
LOGIN_ALLOW_ACTION = "login.allow"
ASSET_LOGIN_REVIEW_ACTION = "asset_login.review"
ASSET_LOGIN_ALLOW_ACTION = "asset_login.allow"

LOGIN_REVIEW_PENDING = "login_review_pending"
ASSET_LOGIN_REVIEW_PENDING = "asset_login_review_pending"

# 8-hour window (not command_review's 10-minute one-shot).
LOGIN_REVIEW_TTL_SECONDS = 8 * 60 * 60

USER_MSG_LOGIN_PENDING = "登录待复核"
USER_MSG_LOGIN_APPLY = "申请登录"
USER_MSG_LOGIN_REUSE = "已有待审申请"
USER_MSG_LOGIN_APPROVED = "已通过，请在 8 小时内重新登录"
USER_MSG_LOGIN_REJECTED = "登录申请未通过"
USER_MSG_LOGIN_REJECT_CONFIRM = "确定拒绝？申请人仍无法登录。"

USER_MSG_ASSET_LOGIN_PENDING = "资产登录待复核"
USER_MSG_ASSET_LOGIN_APPLY = "申请资产登录复核"
USER_MSG_ASSET_LOGIN_APPROVED = "已通过，请在 8 小时内重新连接"
USER_MSG_ASSET_LOGIN_REJECTED = "资产登录未通过"
USER_MSG_ASSET_LOGIN_REJECT_CONFIRM = "确定拒绝？申请人仍无法连接该资产。"

TICKET_TYPE_LOGIN_REQUEST = "login_request"
TICKET_TYPE_ASSET_LOGIN_REVIEW = "asset_login_review"


def is_login_request(request: Any) -> bool:
    action = str(getattr(request, "action", "") or "")
    if action == LOGIN_REQUEST_ACTION:
        return True
    metadata = getattr(request, "metadata", None) or {}
    return isinstance(metadata, dict) and metadata.get("ticket_type") == TICKET_TYPE_LOGIN_REQUEST


def is_asset_login_review_request(request: Any) -> bool:
    action = str(getattr(request, "action", "") or "")
    if action == ASSET_LOGIN_REVIEW_ACTION:
        return True
    metadata = getattr(request, "metadata", None) or {}
    return (
        isinstance(metadata, dict)
        and metadata.get("ticket_type") == TICKET_TYPE_ASSET_LOGIN_REVIEW
    )


def build_login_request_metadata(
    *,
    reviewer_subject_ids: list[str] | None = None,
    matched_acl_id: str = "",
) -> dict[str, Any]:
    return {
        "ticket_type": TICKET_TYPE_LOGIN_REQUEST,
        "reviewer_subject_ids": list(reviewer_subject_ids or []),
        "matched_acl_id": matched_acl_id,
    }


def build_asset_login_review_metadata(
    *,
    asset_id: str,
    account_id: str = "",
    protocol: str = "",
    reviewer_subject_ids: list[str] | None = None,
    matched_acl_id: str = "",
) -> dict[str, Any]:
    return {
        "ticket_type": TICKET_TYPE_ASSET_LOGIN_REVIEW,
        "asset_id": asset_id,
        "account_id": account_id,
        "protocol": protocol,
        "reviewer_subject_ids": list(reviewer_subject_ids or []),
        "matched_acl_id": matched_acl_id,
    }
