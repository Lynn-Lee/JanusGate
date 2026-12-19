"""可写入 error_code 列的精确白名单。

``credential_rotations.error_code`` 与 ``automation_job_runs.error_code`` 都是
``varchar(120)``。这里只保留代码里实际抛出或直接写入的枚举错误码。

不用前缀。``ACCOUNT_`` 这类前缀会让 ``ACCOUNT_SUP3RS3CRET`` 整段落库。
候选文本必须与集合中的某一项完全一致，否则只保存异常类名。
"""

from __future__ import annotations

ERROR_CODE_MAX_LENGTH = 120

# 来源（backend/app 中的整段字符串，或轮换执行器约定码）：
# - 账号作业直接写入或在失败捕获范围内抛出：account_push / verify / backup /
#   gather / remove / gateway_verify，以及 account.check 写入同列的配置码
# - 这些作业解开 Vault 时 provider.unwrap / unwrap_key 抛出的码
# - account.push 使用的 SshChannelError.code（open / start_sftp）
# - 仍在抛、原先未列入的 SSH 稳定码：SSH_COMMAND_FAILED、
#   SSH_HOST_KEY_SCAN_FAILED、SSH_HOST_KEY_SCAN_TIMEOUT、SSH_INTERACTIVE_OPEN_FAILED、
#   SSH_INTERACTIVE_IO_FAILED、SSH_SFTP_UPLOAD_FAILED、
#   SSH_SFTP_DOWNLOAD_FAILED、SSH_CLOSE_FAILED
# - KMS wrap：KMS_WRAP_FAILED、KMS_WRAP_RESPONSE_INVALID
# - 备份：BACKUP_NOT_FOUND、ACCOUNT_BACKUP_RESTORE_FAILED
# - 外层账号作业失败码（捕获内层后改抛）：ACCOUNT_BACKUP_FAILED、
#   ACCOUNT_GATHER_FAILED、
#   ACCOUNT_GATEWAY_VERIFY_FAILED、ACCOUNT_PUSH_FAILED、
#   ACCOUNT_REMOVE_FAILED、ACCOUNT_VERIFY_FAILED
#   （C-8：account.check 确定性失败已提交终态后正常返回让 worker ack，不再抛
#   ACCOUNT_CHECK_FAILED，故该码移出白名单；配置码 ACCOUNT_NOT_FOUND 等仍在列）
# - playbook 与 adhoc 执行器抛出的码
# - CONNECTOR_ROTATION_FAILED：注入的轮换执行器约定码（测试与管理员文档）
# - LOCAL_VAULT_ROTATION_REFUSED：worker 在本地 Vault 上拒绝轮换
# - SSH_INTERACTIVE_READ_TIMEOUT：ssh_interactive 在 prompt 不到时抛出
# - SSH_COMMAND_TIMEOUT / SSH_SFTP_TIMEOUT：run_command 与 account.push 的 SFTP
#   操作超时
# - AUTOMATION_*_TIMED_OUT：worker 包住整个 handler 的作业级硬超时
# - AUTOMATION_DELIVERY_EXHAUSTED / AUTOMATION_POISON_PRIMARY_KEY：
#   进死信前写入作业运行的终态码
PERSISTED_ERROR_CODES: frozenset[str] = frozenset(
    {
        "ACCOUNT_BACKUP_FAILED",
        "ACCOUNT_BACKUP_RESTORE_FAILED",
        "ACCOUNT_GATHER_BOOTSTRAP_NOT_FOUND",
        "ACCOUNT_GATHER_FAILED",
        "ACCOUNT_GATEWAY_VERIFY_FAILED",
        "ACCOUNT_GATEWAY_VERIFY_SSH_ONLY",
        "ACCOUNT_INACTIVE",
        "ACCOUNT_NOT_FOUND",
        "ACCOUNT_NOT_ZONE_GATEWAY",
        "ACCOUNT_PROTOCOL_MISSING",
        "ACCOUNT_PUSH_FAILED",
        "ACCOUNT_PUSH_KEY_ONLY",
        "ACCOUNT_PUSH_SSH_ONLY",
        "ACCOUNT_REMOVE_FAILED",
        "ACCOUNT_REMOVE_SSH_ONLY",
        "ACCOUNT_SECRET_REFERENCE_MISSING",
        "ACCOUNT_USERNAME_MISSING",
        "ACCOUNT_VERIFY_FAILED",
        "ACCOUNT_VERIFY_SSH_ONLY",
        "ADHOC_ARGS_NOT_ALLOWED",
        "ADHOC_ARGS_REQUIRED",
        "ADHOC_ARGS_TOO_LONG",
        "ADHOC_MODULE_NOT_ALLOWED",
        "ANSIBLE_ADHOC_FAILED",
        "ANSIBLE_ADHOC_TIMED_OUT",
        "ANSIBLE_PLAYBOOK_FAILED",
        "ANSIBLE_PLAYBOOK_NOT_ALLOWED",
        "ANSIBLE_PLAYBOOK_TIMED_OUT",
        "ASSET_INACTIVE",
        "AUTOMATION_BACKUP_TIMED_OUT",
        "AUTOMATION_CHANGE_SECRET_TIMED_OUT",
        "AUTOMATION_CHECK_TIMED_OUT",
        "AUTOMATION_DELIVERY_EXHAUSTED",
        "AUTOMATION_GATHER_TIMED_OUT",
        "AUTOMATION_GATEWAY_VERIFY_TIMED_OUT",
        "AUTOMATION_POISON_PRIMARY_KEY",
        "AUTOMATION_PUSH_TIMED_OUT",
        "AUTOMATION_REMOVE_TIMED_OUT",
        "AUTOMATION_ROTATION_TIMED_OUT",
        "AUTOMATION_SCAN_TIMED_OUT",
        "AUTOMATION_VERIFY_TIMED_OUT",
        "BACKUP_KEY_UNAVAILABLE",
        "BACKUP_NOT_FOUND",
        "CONNECTOR_ROTATION_FAILED",
        "GATEWAY_VERIFY_PROBE_FAILED",
        "HOST_KEY_UNAPPROVED",
        "KMS_AWS_SDK_UNAVAILABLE",
        "KMS_UNWRAP_DENIED",
        "KMS_UNWRAP_RESPONSE_INVALID",
        "KMS_WRAP_FAILED",
        "KMS_WRAP_RESPONSE_INVALID",
        "LOCAL_VAULT_ROTATION_REFUSED",
        "SECRET_DATA_KEY_INVALID",
        "SECRET_DATA_KEY_MISSING",
        "SECRET_DECRYPT_FAILED",
        "SECRET_NOT_FOUND",
        "SECRET_REVOKED",
        "SECRET_UNWRAP_APPROVAL_IDENTITY_REQUIRED",
        "SECRET_UNWRAP_APPROVAL_REQUIRED",
        "SECRET_UNWRAP_APPROVAL_SCOPE_MISMATCH",
        "SSH_ACCOUNT_GATHER_EXECUTOR_NOT_CONFIGURED",
        "SSH_ACCOUNT_REMOVE_EXECUTOR_NOT_CONFIGURED",
        "SSH_ALGORITHM_NEGOTIATION_FAILED",
        "SSH_AUTH_FAILED",
        "SSH_CLOSE_FAILED",
        "SSH_COMMAND_FAILED",
        "SSH_COMMAND_TIMEOUT",
        "SSH_CONNECT_FAILED",
        "SSH_CONNECT_TIMEOUT",
        "SSH_CREDENTIAL_MISSING",
        "SSH_HOST_KEY_REJECTED",
        "SSH_HOST_KEY_SCAN_FAILED",
        "SSH_HOST_KEY_SCAN_TIMEOUT",
        "SSH_INTERACTIVE_IO_FAILED",
        "SSH_INTERACTIVE_OPEN_FAILED",
        "SSH_INTERACTIVE_READ_TIMEOUT",
        "SSH_PRIVATE_KEY_INVALID",
        "SSH_PUBLIC_KEY_DERIVE_FAILED",
        "SSH_PUBLIC_KEY_INVALID",
        "SSH_PUSH_FAILED",
        "SSH_SFTP_DOWNLOAD_FAILED",
        "SSH_SFTP_OPEN_FAILED",
        "SSH_SFTP_TIMEOUT",
        "SSH_SFTP_UPLOAD_FAILED",
        "SSH_TRUSTED_HOST_KEY_MISSING",
        "SSH_VERIFY_PROBE_FAILED",
        "UNSUPPORTED_KMS_WRAPPED_KEY",
        "VAULT_SECRET_ID_INVALID",
        "VAULT_SECRET_RESPONSE_INVALID",
        "VAULT_SECRET_UNAVAILABLE",
    }
)


def persisted_error_code(exc: Exception) -> str:
    """把异常收成可落库的错误码。

    依次查看 ``code`` 属性、``args[0]`` 和 ``str(exc)``。去首尾空白后若与白名单
    某一项完全相同，返回该项。否则只返回异常类名，并截断到 120，与列宽一致。

    全大写口令、带前缀的伪造码、私钥片段和自定义 ``__str__`` 都不会原样返回。
    读取 ``code`` 或 ``str(exc)`` 本身失败时，跳过该候选，仍回落到类名。
    """

    named = _allowlisted(_read_attr(exc, "code"))
    if named is not None:
        return named
    if exc.args:
        from_arg = _allowlisted(exc.args[0])
        if from_arg is not None:
            return from_arg
    from_message = _allowlisted(_read_message(exc))
    if from_message is not None:
        return from_message
    return type(exc).__name__[:ERROR_CODE_MAX_LENGTH]


def _allowlisted(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text in PERSISTED_ERROR_CODES:
        return text
    return None


def _read_attr(exc: Exception, name: str) -> object:
    try:
        return getattr(exc, name, None)
    except Exception:
        return None


def _read_message(exc: Exception) -> object:
    try:
        return str(exc)
    except Exception:
        return None
