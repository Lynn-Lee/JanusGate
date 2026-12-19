"""命令规范化、逐段拆分与高危默认拒绝分类（B-4，基线 S-03）。

命令过滤是**纵深防御**而非强安全边界：交互式 shell 的别名、脚本、编码与动态执行
无法穷尽。本模块把输入规范化后拆成逐段命令，对高危类别给出默认拒绝依据；
解析失败 / 空命令 / 超长 / 超复杂度一律 fail-closed（返回失败原因，由判定服务拒绝）。

失败行为：:func:`analyze_command` 不抛异常；任何无法可靠解析的输入都返回带
``failure_reason`` 的结果，调用方必须据此拒绝，不得放行。
"""

from __future__ import annotations

import fnmatch
import re
import shlex
import unicodedata
from dataclasses import dataclass

MAX_COMMAND_LENGTH = 8192
MAX_SEGMENTS = 128
MAX_NESTING_DEPTH = 8

COMMAND_EMPTY = "COMMAND_EMPTY"
COMMAND_TOO_LONG = "COMMAND_TOO_LONG"
COMMAND_PARSE_FAILED = "COMMAND_PARSE_FAILED"
COMMAND_COMPLEXITY_LIMIT = "COMMAND_COMPLEXITY_LIMIT"
COMMAND_HIGH_RISK_DEFAULT_DENY = "COMMAND_HIGH_RISK_DEFAULT_DENY"

# 命令替换 / 子 shell 内容被抽出逐段判定后，在原位置留下的占位符。
_SUBST_PLACEHOLDER = "__CMD_SUBST__"

_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_FORK_BOMB_RE = re.compile(r":\(\)\s*\{")
_DEVICE_REDIRECT_RE = re.compile(
    r"(?:>{1,2}&?|&>)\s*/dev/"
    r"(sd[a-z]|nvme|hd[a-z]|vd[a-z]|xvd|disk|mem|kmem|kcore|loop|dm-|md|mapper|rdisk|sr\d|nbd|zram)"
)
_SQL_LINE_COMMENT_RE = re.compile(r"--[^\n]*")
_SQL_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)

# 数据库协议（与 asset_vault_resolver.DB_CONNECT_PROTOCOLS 及会话模式 db_* 对齐）：
# 这些协议的命令输入是 SQL，走 SQL 语句拆分而非 shell 引号规则。
DB_PROTOCOLS = frozenset(
    {
        "postgresql",
        "mysql",
        "mariadb",
        "sqlserver",
        "oracle",
        "db_postgresql",
        "db_mysql",
        "db_mariadb",
        "db_sqlserver",
        "db_oracle",
    }
)

# SQL 分支内判定「该语句是否按 SQL 处理」的首词集（含方言命令）。
# 注意：SQL 分支只由显式 DB 协议路由进入（见 PolicyDecisionService._command_is_sql），
# 不做首关键词启发式，shell 路径始终走完整 shell 规范化。
_SQL_STATEMENT_STARTERS = frozenset(
    {
        "select",
        "insert",
        "update",
        "delete",
        "with",
        "create",
        "alter",
        "drop",
        "truncate",
        "grant",
        "revoke",
        "copy",
        "show",
        "describe",
        "desc",
        "explain",
        "begin",
        "commit",
        "rollback",
        "call",
        "merge",
        "fetch",
        "prepare",
        "deallocate",
        "vacuum",
        "analyze",
        "reindex",
        "cluster",
        "savepoint",
        "pragma",
        "attach",
        "detach",
        "use",
        "upsert",
        "optimize",
        "repair",
        "checksum",
        "values",
        "table",
        "exec",
        "execute",
        "set",
        "kill",
        "do",
        "declare",
        "start",
        "load",
        "lock",
        "unlock",
        "release",
        "reset",
        "flush",
        "purge",
        "check",
        "rename",
        "replace",
        "comment",
        "notify",
        "listen",
        "unlisten",
        "discard",
        "close",
        "move",
        "refresh",
        "security",
        "abort",
        "end",
    }
)
_DOLLAR_QUOTE_TAG_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$")

# 高危命令名（basename、小写）→ 风险类别码。显式 accept ACL（白名单）可覆盖。
_HIGH_RISK_NAMES: dict[str, str] = {
    # 删除 / 格式化 / 磁盘
    "rm": "destructive_delete",
    "rmdir": "destructive_delete",
    "unlink": "destructive_delete",
    "shred": "destructive_delete",
    "del": "destructive_delete",
    "erase": "destructive_delete",
    "rd": "destructive_delete",
    "mkfs": "disk_format",
    "fdisk": "disk_partition",
    "sfdisk": "disk_partition",
    "cfdisk": "disk_partition",
    "gdisk": "disk_partition",
    "sgdisk": "disk_partition",
    "parted": "disk_partition",
    "wipefs": "disk_format",
    "blkdiscard": "disk_format",
    "dd": "disk_write",
    "hdparm": "disk_write",
    "format": "disk_format",
    "diskpart": "disk_partition",
    "mount": "disk_mount",
    "umount": "disk_mount",
    "swapon": "disk_mount",
    "swapoff": "disk_mount",
    "losetup": "disk_mount",
    "cryptsetup": "disk_mount",
    "lvremove": "disk_partition",
    "vgremove": "disk_partition",
    "pvremove": "disk_partition",
    "mdadm": "disk_partition",
    # 权限 / 账号 / 凭据修改
    "chmod": "permission_change",
    "chown": "permission_change",
    "chgrp": "permission_change",
    "setfacl": "permission_change",
    "chattr": "permission_change",
    "passwd": "credential_change",  # nosec B105 - 命令到高危类别的映射标签，非口令
    "chpasswd": "credential_change",
    "gpasswd": "credential_change",
    "chage": "credential_change",
    "useradd": "account_change",
    "userdel": "account_change",
    "usermod": "account_change",
    "groupadd": "account_change",
    "groupdel": "account_change",
    "groupmod": "account_change",
    "visudo": "privilege_config",
    "vipw": "credential_change",
    "vigr": "credential_change",
    # 关机 / 重启
    "shutdown": "system_stop",
    "reboot": "system_stop",
    "halt": "system_stop",
    "poweroff": "system_stop",
    "telinit": "system_stop",
    # 进程杀除
    "kill": "process_kill",
    "killall": "process_kill",
    "pkill": "process_kill",
    # 远程下载 / 外联 / 横向移动（下载执行与数据外泄通道）
    "curl": "remote_transfer",
    "wget": "remote_transfer",
    "nc": "remote_transfer",
    "ncat": "remote_transfer",
    "netcat": "remote_transfer",
    "socat": "remote_transfer",
    "tftp": "remote_transfer",
    "telnet": "remote_transfer",
    "ssh": "lateral_move",
    "scp": "remote_transfer",
    "sftp": "remote_transfer",
    # 提权 / 命名空间逃逸
    "sudo": "privilege_escalation",
    "su": "privilege_escalation",
    "doas": "privilege_escalation",
    "pkexec": "privilege_escalation",
    "runuser": "privilege_escalation",
    "chroot": "privilege_escalation",
    "nsenter": "privilege_escalation",
    # 包管理（引入任意代码）
    "apt": "package_manage",
    "apt-get": "package_manage",
    "aptitude": "package_manage",
    "yum": "package_manage",
    "dnf": "package_manage",
    "zypper": "package_manage",
    "pacman": "package_manage",
    "rpm": "package_manage",
    "dpkg": "package_manage",
    "pip": "package_manage",
    "pip3": "package_manage",
    "pipx": "package_manage",
    "npm": "package_manage",
    "yarn": "package_manage",
    "pnpm": "package_manage",
    "gem": "package_manage",
    "apk": "package_manage",
    "snap": "package_manage",
    # 防火墙 / 网络配置
    "iptables": "firewall_change",
    "ip6tables": "firewall_change",
    "nft": "firewall_change",
    "ufw": "firewall_change",
    "firewall-cmd": "firewall_change",
    "firewall-offline-cmd": "firewall_change",
    # 内核模块 / 内核执行
    "insmod": "kernel_module",
    "rmmod": "kernel_module",
    "modprobe": "kernel_module",
    "kexec": "kernel_exec",
    # 动态执行 / 脚本
    "eval": "dynamic_exec",
    "source": "script_exec",
    # Windows 破坏性 / 影子副本删除（勒索特征）
    "bcdedit": "boot_config",
}

# 参数敏感的高危规则：命令本身常见且只读用法无害，按子命令/参数判定。
_SYSTEMCTL_DANGEROUS = frozenset(
    {
        "stop",
        "restart",
        "reload",
        "reload-or-restart",
        "reload-or-try-restart",
        "try-restart",
        "kill",
        "enable",
        "edit",
        "disable",
        "mask",
        "reboot",
        "poweroff",
        "halt",
        "kexec",
        "isolate",
        "rescue",
        "emergency",
        "set-default",
        "daemon-reexec",
        "switch-root",
    }
)
_SERVICE_DANGEROUS = frozenset({"stop", "restart", "force-reload"})
_INIT_DANGEROUS = frozenset({"0", "1", "6", "s", "single", "rescue", "emergency"})
_IP_MUTATING_OBJECTS = frozenset(
    {"link", "addr", "route", "rule", "neigh", "netns", "tunnel", "mroute", "mrule"}
)
_IP_MUTATING_VERBS = frozenset({"add", "del", "delete", "set", "change", "replace", "flush"})
_IFCONFIG_MUTATING = frozenset(
    {"up", "down", "netmask", "broadcast", "mtu", "add", "del", "delete", "promisc", "-arp"}
)

# 包装命令：剥掉选项后继续判定内层命令（包装命令自身仍按高危名单分类）。
_WRAPPERS = frozenset(
    {
        "sudo",
        "su",
        "doas",
        "runuser",
        "env",
        "nohup",
        "time",
        "nice",
        "ionice",
        "timeout",
        "stdbuf",
        "setsid",
        "command",
        "exec",
        "builtin",
        "busybox",
        "xargs",
        "chroot",
    }
)
# 带一个额外位置参数（时长 / 目录）的包装命令。
_WRAPPER_POSITIONAL = {"timeout": 1, "chroot": 1}
# 选项本身还要吃一个参数的包装命令选项表。
_WRAPPER_OPT_ARGS: dict[str, frozenset[str]] = {
    "sudo": frozenset({"-u", "-g", "-h", "-p", "-r", "-t", "-U", "-c", "-C", "-D", "-R", "-T"}),
    "su": frozenset({"-s", "-g", "-G", "-w", "-W"}),
    "doas": frozenset({"-u", "-C"}),
    "runuser": frozenset({"-u", "-g", "-G", "-s", "-w", "-W"}),
    "env": frozenset({"-u", "-C", "-S", "-a"}),
    "nice": frozenset({"-n"}),
    "ionice": frozenset({"-c", "-n", "-p"}),
    "timeout": frozenset({"-k", "-s"}),
    "stdbuf": frozenset({"-i", "-o", "-e"}),
    "time": frozenset({"-o", "-f"}),
    "xargs": frozenset({"-I", "-i", "-J", "-n", "-s", "-P", "-L", "-l", "-a", "-E", "-e", "-d"}),
    "setsid": frozenset(),
}

_SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "ash", "csh", "tcsh", "fish"})
_INTERPRETERS = _SHELLS | frozenset(
    {
        "python",
        "python3",
        "perl",
        "ruby",
        "node",
        "nodejs",
        "php",
        "lua",
        "tclsh",
        "expect",
        "osascript",
        "powershell",
        "pwsh",
        "cmd",
    }
)
_INTERPRETER_CODE_FLAGS = frozenset({"-c", "-e", "-r", "-command", "-encodedcommand", "-enc"})

# 凭据 / 敏感文件读取（任意命令触达这些路径都按高危）。
_SENSITIVE_PATH_SUBSTRINGS = (
    "/etc/shadow",
    "/etc/gshadow",
    "/etc/master.passwd",
    "/etc/security/opasswd",
    "/proc/kcore",
    "/dev/mem",
    "/dev/kmem",
    ".aws/credentials",
    ".kube/config",
    ".netrc",
    ".pgpass",
)
_SENSITIVE_KEY_BASENAMES = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")
_SENSITIVE_GLOB_TARGETS = (
    "/etc/shadow",
    "/etc/gshadow",
    "/etc/master.passwd",
    "/root/.ssh/id_rsa",
    "/home/user/.ssh/id_rsa",
)

# SQL 高危：首关键词 / 危险函数（数据库代理与 shell 共用同一判定入口）。
_SQL_DANGEROUS_FIRST = frozenset(
    {"drop", "truncate", "delete", "grant", "revoke", "shutdown", "kill"}
)
_SQL_DANGEROUS_FUNCTIONS = frozenset(
    {
        "xp_cmdshell",
        "sp_configure",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "lo_import",
        "lo_export",
        "dblink_exec",
    }
)


class _ParseError(Exception):
    """内部解析失败；对外统一转成 fail-closed 的 failure_reason。"""


class _ComplexityError(_ParseError):
    """嵌套 / 段数超出工程上限；对外映射 COMMAND_COMPLEXITY_LIMIT。"""


@dataclass(frozen=True)
class CommandSegment:
    """拆分后的单段命令：原始文本、规范化文本与高危风险码。"""

    raw: str
    normalized: str
    risk_codes: tuple[str, ...]

    @property
    def high_risk(self) -> bool:
        return bool(self.risk_codes)

    @property
    def match_texts(self) -> tuple[str, ...]:
        """供 ACL 命令组匹配的文本变体（原始段 + 去引号规范化段）。"""

        return (self.raw, self.normalized)


@dataclass(frozen=True)
class CommandAnalysis:
    """整条命令的分析结果；``failure_reason`` 非空时调用方必须拒绝。"""

    segments: tuple[CommandSegment, ...] = ()
    failure_reason: str = ""


def analyze_command(command: str, *, sql_mode: bool = False) -> CommandAnalysis:
    """规范化并逐段分析一条命令；失败时返回 fail-closed 原因，绝不抛异常。

    步骤：NFKC 归一（全角→半角）、剔除零宽/控制字符、删除反斜杠续接对、
    引号感知拆分（``;`` 换行 ``&&`` ``||`` ``|`` ``&`` 子 shell ``$()`` 反引号
    ``(...)`` ``{ …; }`` 进程替换）、逐段 ANSI-C 引用（``$'…'``）解码与去引号分词、
    包装命令剥壳、高危分类。``sql_mode=True``（仅显式数据库协议路由）时改按 SQL 语句
    拆分（豁免注释 / dollar-quoting / 转义引号，不按 shell 引号规则）。
    空命令、超长（>8192）、NUL、引号/括号不配对、分词失败返回 COMMAND_PARSE_FAILED；
    段数 >128、嵌套 >8 层返回 COMMAND_COMPLEXITY_LIMIT。
    """

    if not command or not command.strip():
        return CommandAnalysis(failure_reason=COMMAND_EMPTY)
    if len(command) > MAX_COMMAND_LENGTH:
        return CommandAnalysis(failure_reason=COMMAND_TOO_LONG)
    if "\x00" in command:
        return CommandAnalysis(failure_reason=COMMAND_PARSE_FAILED)
    text = unicodedata.normalize("NFKC", command)
    text = "".join(
        ch
        for ch in text
        if ch in "\t\n\r" or unicodedata.category(ch) not in ("Cc", "Cf")
    )
    if not text.strip():
        return CommandAnalysis(failure_reason=COMMAND_EMPTY)
    try:
        if sql_mode:
            statements = _split_sql_statements(text)
            if len(statements) > MAX_SEGMENTS:
                return CommandAnalysis(failure_reason=COMMAND_COMPLEXITY_LIMIT)
            segments = tuple(_build_sql_segment(stmt) for stmt in statements)
        else:
            pieces = _split_segments(text, depth=0)
            if len(pieces) > MAX_SEGMENTS:
                return CommandAnalysis(failure_reason=COMMAND_COMPLEXITY_LIMIT)
            segments = tuple(
                _build_segment(raw, receives_pipe, depth=0) for raw, receives_pipe in pieces
            )
    except _ComplexityError:
        return CommandAnalysis(failure_reason=COMMAND_COMPLEXITY_LIMIT)
    except _ParseError:
        return CommandAnalysis(failure_reason=COMMAND_PARSE_FAILED)
    except RecursionError:
        return CommandAnalysis(failure_reason=COMMAND_COMPLEXITY_LIMIT)
    segments = tuple(seg for seg in segments if seg.raw.strip())
    if not segments:
        return CommandAnalysis(failure_reason=COMMAND_EMPTY)
    return CommandAnalysis(segments=segments)


def _find_matching_paren(text: str, start: int) -> int:
    """返回与 ``text[start] == '('`` 配对的右括号下标；不配对抛 _ParseError。"""

    depth = 0
    quote: str | None = None
    i = start
    while i < len(text):
        ch = text[i]
        if quote is not None:
            if quote == '"' and ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "\\":
            i += 2
            continue
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise _ParseError("unbalanced parenthesis")


def _find_matching_brace(text: str, start: int) -> int:
    """返回与 ``text[start] == '{'`` 配对的右花括号下标；不配对抛 _ParseError。"""

    depth = 0
    quote: str | None = None
    i = start
    while i < len(text):
        ch = text[i]
        if quote is not None:
            if quote == '"' and ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "\\":
            i += 2
            continue
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise _ParseError("unbalanced brace")


def _skip_ansi_c_quote(text: str, start: int) -> int:
    """``text[start]`` 为 ``$'`` 的起始；返回闭合单引号下标（尊重反斜杠转义）。"""

    i = start + 2
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "'":
            return i
        i += 1
    raise _ParseError("unterminated ANSI-C quote")


def _split_segments(text: str, *, depth: int) -> list[tuple[str, bool]]:
    """引号感知拆分；返回 ``(段文本, 是否承接管道输入)`` 列表。"""

    if depth > MAX_NESTING_DEPTH:
        raise _ComplexityError("nesting too deep")
    pieces: list[tuple[str, bool]] = []
    buf: list[str] = []
    quote: str | None = None
    pending_pipe = False
    i = 0

    def flush(separator: str) -> None:
        nonlocal pending_pipe
        raw = "".join(buf).strip()
        if raw:
            pieces.append((raw, pending_pipe))
        buf.clear()
        pending_pipe = separator in ("|", "|&")

    def extend_group(inner: str) -> None:
        """子 shell / 花括号组：递归拆段，组内每段都继承外层管道上下文（保守判定）。"""

        inner_pieces = _split_segments(inner, depth=depth + 1)
        if pending_pipe:
            inner_pieces = [(raw, True) for raw, _ in inner_pieces]
        pieces.extend(inner_pieces)

    while i < len(text):
        ch = text[i]
        if quote is not None:
            if quote == '"' and ch == "\\" and i + 1 < len(text):
                nxt = text[i + 1]
                if nxt == "\n":
                    i += 2
                    continue
                if nxt == "\r":
                    i += 3 if text.startswith("\r\n", i + 1) else 2
                    continue
                buf.append(ch)
                buf.append(nxt)
                i += 2
                continue
            if quote == '"' and ch == "$" and text.startswith("$(", i):
                end = _find_matching_paren(text, i + 1)
                pieces.extend(_split_segments(text[i + 2 : end], depth=depth + 1))
                buf.append(_SUBST_PLACEHOLDER)
                i = end + 1
                continue
            if quote == '"' and ch == "`":
                end = text.find("`", i + 1)
                if end < 0:
                    raise _ParseError("unbalanced backtick")
                pieces.extend(_split_segments(text[i + 1 : end], depth=depth + 1))
                buf.append(_SUBST_PLACEHOLDER)
                i = end + 1
                continue
            if ch == quote:
                quote = None
            buf.append(ch)
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "\\":
            if text.startswith("\n", i + 1):
                i += 2
                continue
            if text.startswith("\r\n", i + 1):
                i += 3
                continue
            if text.startswith("\r", i + 1):
                i += 2
                continue
            if i + 1 < len(text):
                buf.append(ch)
                buf.append(text[i + 1])
                i += 2
                continue
        if ch == "$" and text.startswith("$'", i):
            end = _skip_ansi_c_quote(text, i)
            buf.append(text[i : end + 1])
            i = end + 1
            continue
        if ch == "$" and text.startswith("$(", i):
            end = _find_matching_paren(text, i + 1)
            pieces.extend(_split_segments(text[i + 2 : end], depth=depth + 1))
            buf.append(_SUBST_PLACEHOLDER)
            i = end + 1
            continue
        if ch == "`":
            end = text.find("`", i + 1)
            if end < 0:
                raise _ParseError("unbalanced backtick")
            pieces.extend(_split_segments(text[i + 1 : end], depth=depth + 1))
            buf.append(_SUBST_PLACEHOLDER)
            i = end + 1
            continue
        if ch in "<>" and text.startswith("(", i + 1):
            end = _find_matching_paren(text, i + 1)
            pieces.extend(_split_segments(text[i + 2 : end], depth=depth + 1))
            buf.append(_SUBST_PLACEHOLDER)
            i = end + 1
            continue
        if ch == "(" and (not buf or not "".join(buf).strip()):
            end = _find_matching_paren(text, i)
            extend_group(text[i + 1 : end])
            i = end + 1
            continue
        if (
            ch == "{"
            and (not buf or not "".join(buf).strip())
            and (i + 1 >= len(text) or text[i + 1] in " \t\n\r;")
        ):
            end = _find_matching_brace(text, i)
            extend_group(text[i + 1 : end])
            i = end + 1
            continue
        if ch in ";\n\r":
            flush(";")
            i += 1
            continue
        if ch == "&":
            if text.startswith("&&", i):
                flush("&&")
                i += 2
            elif text.startswith("&>", i) or (buf and buf[-1] == ">"):
                buf.append("&")
                i += 1
            else:
                flush("&")
                i += 1
            continue
        if ch == "|":
            if text.startswith("||", i):
                flush("||")
                i += 2
            elif text.startswith("|&", i):
                flush("|&")
                i += 2
            else:
                flush("|")
                i += 1
            continue
        buf.append(ch)
        i += 1
    if quote is not None:
        raise _ParseError("unbalanced quote")
    flush(";")
    return pieces


def _command_name(token: str) -> str:
    """取命令名：去路径前缀、小写（``/bin/rm`` → ``rm``）。"""

    return token.replace("\\", "/").rsplit("/", 1)[-1].lower()


_ANSI_SIMPLE_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "v": "\v",
    "e": "\x1b",
    "E": "\x1b",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "?": "?",
}


def _decode_ansi_escape(text: str, j: int) -> tuple[str, int]:
    """解码 ``$'…'`` 内 ``text[j] == '\\'`` 起的转义；返回 (解码结果, 下一位置)。"""

    if j + 1 >= len(text):
        return "\\", j + 1
    ch = text[j + 1]
    if ch in _ANSI_SIMPLE_ESCAPES:
        return _ANSI_SIMPLE_ESCAPES[ch], j + 2
    if ch in "xXuU":
        width = {"x": 2, "u": 4, "U": 8}[ch]
        digits = ""
        k = j + 2
        while k < len(text) and len(digits) < width and text[k] in "0123456789abcdefABCDEF":
            digits += text[k]
            k += 1
        if digits:
            try:
                return chr(int(digits, 16)), k
            except ValueError:
                return "\\" + ch, j + 2
        return "\\" + ch, j + 2
    if ch in "01234567":
        digits = ""
        k = j + 1
        while k < len(text) and len(digits) < 3 and text[k] in "01234567":
            digits += text[k]
            k += 1
        return chr(int(digits, 8)), k
    if ch == "c" and j + 2 < len(text):
        return chr(ord(text[j + 2]) & 0x1F), j + 3
    # 未识别转义按 bash 语义保留反斜杠。
    return "\\" + ch, j + 2


def _decode_ansi_c_quotes(text: str) -> str:
    """把 shell ANSI-C 引用 ``$'…'`` 解码为等价的单引号字面量；``$"…"`` 去 ``$``。

    解码 ``\\n`` ``\\xNN`` ``\\NNN`` ``\\uNNNN`` 等转义后再交给 shlex，
    使 ``$'\\x72\\x6d'`` 与 ``rm`` 同样被识别。不配对抛 _ParseError。
    """

    out: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote == "'":
            out.append(ch)
            if ch == "'":
                quote = None
            i += 1
            continue
        if quote == '"':
            if ch == "\\" and i + 1 < len(text):
                out.append(text[i : i + 2])
                i += 2
                continue
            out.append(ch)
            if ch == '"':
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < len(text):
            out.append(text[i : i + 2])
            i += 2
            continue
        if ch == "$" and text.startswith("$'", i):
            end = _skip_ansi_c_quote(text, i)
            decoded: list[str] = []
            k = i + 2
            while k < end:
                if text[k] == "\\":
                    piece, k = _decode_ansi_escape(text, k)
                    decoded.append(piece)
                    continue
                decoded.append(text[k])
                k += 1
            literal = "".join(decoded).replace("'", "'\\''")
            out.append("'" + literal + "'")
            i = end + 1
            continue
        if ch == "$" and text.startswith('$"', i):
            out.append('"')
            quote = '"'
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _build_segment(raw: str, receives_pipe: bool, *, depth: int) -> CommandSegment:
    try:
        tokens = shlex.split(_decode_ansi_c_quotes(raw), posix=True)
    except ValueError as exc:
        raise _ParseError("tokenize failed") from exc
    normalized = " ".join(tokens)
    risks: list[str] = []
    if _FORK_BOMB_RE.search(raw):
        risks.append("fork_bomb")
    if _DEVICE_REDIRECT_RE.search(raw):
        risks.append("device_write")
    risks.extend(_sql_risks(tokens))
    risks.extend(_sensitive_path_risks(tokens))
    risks.extend(_classify_tokens(tokens, receives_pipe=receives_pipe, depth=depth))
    return CommandSegment(raw=raw, normalized=normalized, risk_codes=tuple(dict.fromkeys(risks)))


def _strip_assignments(tokens: list[str]) -> list[str]:
    work = list(tokens)
    while work and _ASSIGNMENT_RE.match(work[0]):
        work.pop(0)
    return work


def _skip_wrapper_args(name: str, args: list[str]) -> list[str]:
    """剥掉包装命令的选项，返回内层命令 tokens（可能为空）。"""

    opt_args = _WRAPPER_OPT_ARGS.get(name, frozenset())
    work = list(args)
    if name in ("sudo", "su", "doas", "runuser") and any(
        flag in work for flag in ("-i", "-s", "-", "-l", "--login")
    ):
        # 登录 shell：没有可静态解析的内层命令；提权本身已按高危处理。
        return []
    i = 0
    while i < len(work):
        token = work[i]
        if token == "--":  # nosec B105 - shell 选项结束符比较，非口令
            i += 1
            break
        if token.startswith("-") and token != "-":  # nosec B105 - shell 选项占位符比较，非口令
            if token in opt_args:
                i += 2
            else:
                i += 1
            continue
        break
    work = work[i:]
    for _ in range(_WRAPPER_POSITIONAL.get(name, 0)):
        if work:
            work.pop(0)
    return _strip_assignments(work)


def _classify_tokens(tokens: list[str], *, receives_pipe: bool, depth: int) -> list[str]:
    if depth > MAX_NESTING_DEPTH:
        raise _ComplexityError("nesting too deep")
    work = _strip_assignments(tokens)
    if not work:
        return []
    first = work[0]
    name = _command_name(first)
    args = work[1:]
    risks: list[str] = []

    if _SUBST_PLACEHOLDER in first or "${" in first or "$(" in first:
        risks.append("dynamic_command_name")
    if any(ch in first for ch in "*?["):
        pattern = _command_name(first)
        if any(fnmatch.fnmatchcase(candidate, pattern) for candidate in _HIGH_RISK_NAMES):
            risks.append("glob_high_risk")

    category = _HIGH_RISK_NAMES.get(name)
    if category is None and name.startswith("mkfs."):
        category = "disk_format"
    if category is not None:
        risks.append(category)
    risks.extend(_argument_sensitive_risks(name, args))

    if receives_pipe and name in _INTERPRETERS:
        risks.append("pipe_to_interpreter")

    if name in _WRAPPERS:
        if name == "env" and "-S" in args:
            idx = args.index("-S")
            if idx + 1 < len(args):
                risks.extend(_recurse_script(args[idx + 1], depth=depth))
        if name == "xargs" and not _skip_wrapper_args(name, args):
            return risks
        inner = _skip_wrapper_args(name, args)
        if name in ("sudo", "su", "doas", "runuser") and "-c" in args:
            idx = args.index("-c")
            if idx + 1 < len(args):
                risks.extend(_recurse_script(args[idx + 1], depth=depth))
        risks.extend(_classify_tokens(inner, receives_pipe=False, depth=depth + 1))
        return risks

    if name in _SHELLS and "-c" in args:
        idx = args.index("-c")
        if idx + 1 < len(args):
            risks.extend(_recurse_script(args[idx + 1], depth=depth))
        return risks
    if name == "eval":
        risks.extend(_recurse_script(" ".join(args), depth=depth))
        return risks
    if name in _INTERPRETERS:
        lowered = [arg.lower() for arg in args]
        if any(flag in lowered for flag in _INTERPRETER_CODE_FLAGS):
            risks.append("dynamic_exec")
        elif any(not arg.startswith("-") for arg in args):
            risks.append("script_exec")
        return risks
    if name == "find":
        risks.extend(_find_risks(args, depth=depth))
        return risks
    if name == "ssh":
        risks.extend(_ssh_remote_risks(args, depth=depth))
        return risks
    if name in ("awk", "gawk", "mawk") and any("system(" in arg for arg in args):
        risks.append("dynamic_exec")
    if name == "tar" and any(arg.startswith("--to-command") for arg in args):
        risks.append("dynamic_exec")
    if name in _DB_CLIENTS:
        risks.extend(_db_client_risks(name, args, depth=depth))
    return risks


_DB_CLIENTS = frozenset({"psql", "mysql", "mariadb", "sqlcmd", "sqlite3", "redis-cli"})


def _db_client_risks(name: str, args: list[str], *, depth: int) -> list[str]:
    """数据库客户端内联 SQL 按 SQL 语句逐段判定（含多语句、--flag=value、附着短选项）。

    另覆盖：mysql ``--system``（直接执行 shell）、psql ``-f/--file`` 与 sqlcmd ``-i``
    （执行内容未知的 SQL 文件，默认拒绝）、内联 ``\\!`` shell 转义与 ``\\i``/``\\.``/
    ``source`` 文件包含、``\\copy … program``。解析失败按高危 fail-closed；段数超限抛
    _ComplexityError。
    """

    if name == "redis-cli":
        lowered = [arg.lower() for arg in args]
        if any(arg in ("flushall", "flushdb", "shutdown", "config", "script") for arg in lowered):
            return ["sql_destructive"]
        return []
    if depth + 1 > MAX_NESTING_DEPTH:
        raise _ComplexityError("nesting too deep")
    sqls: list[str] = []
    risks: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-c", "-e", "-Q", "--command", "--execute", "--system"):
            if i + 1 < len(args):
                if arg == "--system":
                    risks.extend(_recurse_script(args[i + 1], depth=depth))
                else:
                    sqls.append(args[i + 1])
            i += 2
            continue
        if arg.startswith(("--command=", "--execute=", "--system=")):
            key, _, value = arg.partition("=")
            if key == "--system":
                risks.extend(_recurse_script(value, depth=depth))
            else:
                sqls.append(value)
            i += 1
            continue
        if (name == "psql" and arg in ("-f", "--file")) or (
            name == "sqlcmd" and arg == "-i"
        ):
            risks.append("sql_file_unknown")
            i += 2
            continue
        if arg.startswith("--file=") and name == "psql":
            risks.append("sql_file_unknown")
            i += 1
            continue
        if (
            name in ("psql", "mysql", "mariadb", "sqlcmd")
            and arg[:2] in ("-c", "-e", "-Q")
            and len(arg) > 2
        ):
            sqls.append(arg[2:])
            i += 1
            continue
        if name == "sqlite3" and not arg.startswith("-"):
            sqls.append(arg)
        i += 1
    for sql in sqls:
        risks.extend(_db_inline_sql_risks(sql, depth=depth))
    return risks


def _db_inline_sql_risks(sql: str, *, depth: int) -> list[str]:
    """内联 SQL 值：先查客户端元命令（\\! / \\i / \\. / source / \\copy program），再逐语句判定。"""

    risks: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("\\!"):
            risks.extend(_recurse_script(stripped[2:], depth=depth))
        elif stripped.startswith(("\\i", "\\ir", "\\.")) or stripped.split()[:1] == ["source"]:
            risks.append("sql_file_unknown")
        elif stripped.startswith("\\copy") and "program" in stripped.lower():
            risks.append("sql_os_exec")
    try:
        statements = _split_sql_statements(sql)
    except _ParseError:
        risks.append("unparseable_script")
        return risks
    if len(statements) > MAX_SEGMENTS:
        raise _ComplexityError("too many segments")
    for stmt in statements:
        risks.extend(_build_sql_segment(stmt).risk_codes)
    return risks


def _recurse_script(script: str, *, depth: int) -> list[str]:
    """把 ``sh -c`` / ``eval`` 的脚本参数再拆段判定；解析失败按高危 fail-closed。"""

    if depth + 1 > MAX_NESTING_DEPTH:
        raise _ComplexityError("nesting too deep")
    try:
        pieces = _split_segments(script, depth=depth + 1)
    except _ComplexityError:
        raise
    except _ParseError:
        return ["unparseable_script"]
    if len(pieces) > MAX_SEGMENTS:
        raise _ComplexityError("too many segments")
    risks: list[str] = []
    for raw, receives_pipe in pieces:
        if not raw.strip():
            continue
        try:
            tokens = shlex.split(_decode_ansi_c_quotes(raw), posix=True)
        except ValueError:
            risks.append("unparseable_script")
            continue
        risks.extend(_sensitive_path_risks(tokens))
        risks.extend(_sql_risks(tokens))
        risks.extend(_classify_tokens(tokens, receives_pipe=receives_pipe, depth=depth + 1))
    return risks


def _argument_sensitive_risks(name: str, args: list[str]) -> list[str]:
    lowered = [arg.lower() for arg in args]
    if name == "systemctl" and any(arg in _SYSTEMCTL_DANGEROUS for arg in lowered):
        return ["service_stop"]
    if name == "service" and any(arg in _SERVICE_DANGEROUS for arg in lowered):
        return ["service_stop"]
    if name == "init" and any(arg in _INIT_DANGEROUS for arg in lowered):
        return ["system_stop"]
    if (
        name == "ip"
        and len(lowered) >= 2
        and lowered[0] in _IP_MUTATING_OBJECTS
        and any(arg in _IP_MUTATING_VERBS for arg in lowered[1:])
    ):
        return ["network_change"]
    if name == "ifconfig" and any(arg in _IFCONFIG_MUTATING for arg in lowered):
        return ["network_change"]
    if name == "sysctl" and (
        "-w" in lowered or "--write" in lowered or any("=" in arg for arg in args)
    ):
        return ["kernel_param_write"]
    if name == "crontab" and "-r" in lowered:
        return ["scheduled_task_wipe"]
    if name == "setenforce" and any(arg in ("0", "permissive") for arg in lowered):
        return ["security_disable"]
    if name == "history" and "-c" in lowered:
        return ["audit_evasion"]
    if name == "reg" and any(arg in ("add", "delete", "import") for arg in lowered):
        return ["registry_change"]
    if name == "vssadmin" and "delete" in lowered:
        return ["shadow_copy_delete"]
    if name == "wbadmin" and "delete" in lowered:
        return ["backup_delete"]
    if name == "net" and any(arg in ("user", "localgroup") for arg in lowered):
        return ["account_change"]
    return []


def _find_risks(args: list[str], *, depth: int) -> list[str]:
    risks: list[str] = []
    if "-delete" in args:
        risks.append("destructive_delete")
    for flag in ("-exec", "-execdir", "-ok", "-okdir"):
        if flag not in args:
            continue
        idx = args.index(flag) + 1
        inner: list[str] = []
        while idx < len(args) and args[idx] not in (";", "+"):
            inner.append(args[idx])
            idx += 1
        if inner:
            risks.extend(_classify_tokens(inner, receives_pipe=False, depth=depth + 1))
    return risks


def _ssh_remote_risks(args: list[str], *, depth: int) -> list[str]:
    """ssh 本身已按横向移动高危；这里再把远端命令串拆段判定。"""

    opt_args = frozenset(
        {"-p", "-l", "-i", "-o", "-J", "-F", "-L", "-R", "-D", "-W", "-b", "-c", "-m", "-S", "-E", "-Q", "-O"}
    )
    i = 0
    while i < len(args):
        token = args[i]
        if token == "--":  # nosec B105 - shell 选项结束符比较，非口令
            i += 1
            break
        if token.startswith("-"):
            i += 2 if token in opt_args else 1
            continue
        break
    remote = args[i + 1 :]
    if not remote:
        return []
    return _recurse_script(" ".join(remote), depth=depth)


def _sensitive_path_risks(tokens: list[str]) -> list[str]:
    for token in tokens:
        lowered = token.lower()
        if any(part in lowered for part in _SENSITIVE_PATH_SUBSTRINGS):
            return ["credential_read"]
        basename = lowered.rsplit("/", 1)[-1]
        if basename in _SENSITIVE_KEY_BASENAMES:
            return ["credential_read"]
        if any(ch in lowered for ch in "*?[") and "/" in lowered:
            literal = lowered.strip("*?[]")
            if len(literal) >= 3 and any(
                fnmatch.fnmatchcase(target, lowered) for target in _SENSITIVE_GLOB_TARGETS
            ):
                return ["credential_read"]
    return []


def _split_sql_statements(text: str) -> list[str]:
    """按 SQL 语义拆分多语句：豁免行/块注释、单双引号（含转义与双写）、反引号、dollar-quoting。

    只在上述结构之外的 ``;`` 处拆分；换行不是语句分隔符。不配对的引号 / 注释 /
    dollar-quoting 抛 _ParseError（fail-closed）。
    """

    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if text.startswith("--", i) or ch == "#":
            newline = text.find("\n", i)
            i = n if newline < 0 else newline + 1
            buf.append(" ")
            continue
        if text.startswith("/*", i):
            depth = 1
            j = i + 2
            while j < n and depth:
                if text.startswith("/*", j):
                    depth += 1
                    j += 2
                elif text.startswith("*/", j):
                    depth -= 1
                    j += 2
                else:
                    j += 1
            if depth:
                raise _ParseError("unterminated block comment")
            buf.append(" ")
            i = j
            continue
        if ch in "'\"`":
            j = i + 1
            while j < n:
                if ch != "`" and text[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if text[j] == ch:
                    if j + 1 < n and text[j + 1] == ch:
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                raise _ParseError("unbalanced quote")
            buf.append(text[i : j + 1])
            i = j + 1
            continue
        if ch == "$":
            match = _DOLLAR_QUOTE_TAG_RE.match(text, i)
            if match:
                tag = match.group(0)
                end = text.find(tag, match.end())
                if end < 0:
                    raise _ParseError("unterminated dollar quote")
                buf.append(text[i : end + len(tag)])
                i = end + len(tag)
                continue
        if ch == ";":
            statement = "".join(buf).strip()
            if statement:
                statements.append(statement)
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    statement = "".join(buf).strip()
    if statement:
        statements.append(statement)
    return statements


def _build_sql_segment(raw: str) -> CommandSegment:
    """SQL 语句段：按 SQL 口径分类；首词非 SQL 关键词的混合语句再按 shell 口径判定。"""

    words = raw.split()
    normalized = " ".join(words)
    risks: list[str] = []
    risks.extend(_sql_risks(words))
    risks.extend(_sensitive_path_risks(words))
    first = words[0].strip("(),;\"'`").lower() if words else ""
    if first and first not in _SQL_STATEMENT_STARTERS:
        if _FORK_BOMB_RE.search(raw):
            risks.append("fork_bomb")
        if _DEVICE_REDIRECT_RE.search(raw):
            risks.append("device_write")
        try:
            tokens = shlex.split(_decode_ansi_c_quotes(raw), posix=True)
        except ValueError:
            risks.append("unparseable_statement")
        else:
            risks.extend(_classify_tokens(tokens, receives_pipe=False, depth=0))
    return CommandSegment(raw=raw, normalized=normalized, risk_codes=tuple(dict.fromkeys(risks)))


def _sql_risks(tokens: list[str]) -> list[str]:
    """SQL 语句高危分类：首关键词 / 危险函数 / 无 WHERE 的 UPDATE / COPY PROGRAM。"""

    if not tokens:
        return []
    text = " ".join(tokens)
    stripped = _SQL_BLOCK_COMMENT_RE.sub(" ", text)
    stripped = _SQL_LINE_COMMENT_RE.sub(" ", stripped).strip()
    if not stripped or stripped.startswith("#"):
        return []
    words = [word.strip("(),;\"'`").lower() for word in stripped.split()]
    words = [word for word in words if word]
    if not words:
        return []
    first = words[0]
    risks: list[str] = []
    if first in _SQL_DANGEROUS_FIRST:
        risks.append("sql_destructive")
    elif (
        len(words) > 1
        and (
            (first == "alter" and words[1] in ("user", "role", "system"))
            or (first == "create" and words[1] in ("user", "role"))
        )
    ):
        risks.append("sql_privilege")
    elif first == "update" and "where" not in words:
        risks.append("sql_mass_update")
    elif first == "explain" and any(word in _SQL_DANGEROUS_FIRST for word in words[1:]):
        risks.append("sql_destructive")
    elif first in ("exec", "execute"):
        risks.append("sql_dynamic_exec")
    elif first == "copy" and "program" in words:
        risks.append("sql_os_exec")
    if any(word in _SQL_DANGEROUS_FUNCTIONS for word in words) or any(
        re.search(rf"\b{func}\b", stripped) for func in _SQL_DANGEROUS_FUNCTIONS
    ):
        risks.append("sql_dangerous_function")
    return risks