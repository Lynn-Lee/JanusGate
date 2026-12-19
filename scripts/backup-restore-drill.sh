#!/usr/bin/env bash
# JanusGate 备份恢复演练（E-2b，基线 Q-06）。
#
# 流程：读源库 alembic head → 拒绝非法/同名/已存在目标 → pg_dump(custom) →
# CREATE DATABASE 演练库 → pg_restore → 校验 head/关键表/序列/索引 →
# 可选 verify-audit-chain → 退出时 DROP 演练库并清理临时目录。
# 输出只含结构化摘要；连接串密码与完整 URL 一律脱敏，不回显业务行内容。
#
# 必填环境变量：
#   JANUSGATE_BACKUP_SOURCE_URL   源库 URL（postgresql://、postgres:// 或
#                               postgresql+asyncpg://，user[:password]@host[:port]/dbname；
#                               密码中的特殊字符须 percent-encode）
#   JANUSGATE_BACKUP_DRILL_DB     演练目标库名（必须不同于源库；已存在即拒绝，
#                               只允许 [A-Za-z_][A-Za-z0-9_]{0,62}）
# 可选环境变量：
#   JANUSGATE_BACKUP_EXPECTED_HEAD      预期 alembic head（默认以源库实测为准）
#   JANUSGATE_BACKUP_VERIFY_TENANT_ID   设置后对演练库跑 verify-audit-chain；
#                                       需要与源部署一致的 SECRET_KEY /
#                                       AUDIT_CHAIN_HMAC_SECRET / FIELD_ENCRYPTION_* 环境
#   JANUSGATE_BACKUP_PYTHON             跑 CLI 的解释器（默认 python3）
#   PG_DUMP / PG_RESTORE / PSQL         客户端命令覆盖（可多词，按空白拆分；
#                                       覆盖时不做 Docker host 重写）
#   JANUSGATE_BACKUP_CLIENT_IMAGE       Docker 自动模式的客户端镜像
#                                       （默认 postgres:16-alpine）
#
# 客户端解析顺序：显式覆盖 > 本机 pg_dump/pg_restore/psql > Docker 客户端容器
# （localhost/127.0.0.1 自动重写为 host.docker.internal）。密码只经 PGPASSWORD
# 传递，不进 argv。用法与恢复后验证清单见 docs/site/runbooks.md「备份与恢复演练（E-2b）」。
set -euo pipefail
export LC_ALL=C

fail() {
  printf 'step=%s status=failed reason=%s\n' "$1" "$2" >&2
  exit 1
}

step_ok() {
  printf 'step=%s status=ok%s\n' "$1" "${2:+ $2}"
}

now_s() { date +%s; }

# ---- 输入校验（任何客户端调用之前） ----------------------------------------

source_url="${JANUSGATE_BACKUP_SOURCE_URL:-}"
drill_db="${JANUSGATE_BACKUP_DRILL_DB:-}"
expected_head="${JANUSGATE_BACKUP_EXPECTED_HEAD:-}"
verify_tenant="${JANUSGATE_BACKUP_VERIFY_TENANT_ID:-}"
python_bin="${JANUSGATE_BACKUP_PYTHON:-python3}"
client_image="${JANUSGATE_BACKUP_CLIENT_IMAGE:-postgres:16-alpine}"
drill_url=""

[ -n "$source_url" ] || fail validate_inputs "JANUSGATE_BACKUP_SOURCE_URL is required"
[ -n "$drill_db" ] || fail validate_inputs "JANUSGATE_BACKUP_DRILL_DB is required"

url_re='^(postgresql|postgres)(\+asyncpg)?://([A-Za-z0-9._~%-]+)(:([^@]*))?@([A-Za-z0-9._-]+)(:([0-9]{1,5}))?/([A-Za-z0-9_][A-Za-z0-9_-]*)$'
if [[ ! "$source_url" =~ $url_re ]]; then
  fail validate_inputs "JANUSGATE_BACKUP_SOURCE_URL must be postgresql://user[:password]@host[:port]/dbname (percent-encode special characters; no query/fragment)"
fi
src_user_raw="${BASH_REMATCH[3]}"
src_password_raw="${BASH_REMATCH[5]:-}"
src_host="${BASH_REMATCH[6]}"
src_port="${BASH_REMATCH[8]:-5432}"
src_db="${BASH_REMATCH[9]}"

if [ "$src_port" -lt 1 ] || [ "$src_port" -gt 65535 ]; then
  fail validate_inputs "source port out of range"
fi

drill_db_re='^[A-Za-z_][A-Za-z0-9_]{0,62}$'
if [[ ! "$drill_db" =~ $drill_db_re ]]; then
  fail validate_inputs "JANUSGATE_BACKUP_DRILL_DB must match [A-Za-z_][A-Za-z0-9_]{0,62}"
fi
if [ "$drill_db" = "$src_db" ] || [ "$(printf '%s' "$drill_db" | tr '[:upper:]' '[:lower:]')" = "$(printf '%s' "$src_db" | tr '[:upper:]' '[:lower:]')" ]; then
  fail validate_inputs "drill database must differ from the source database; refusing to overwrite the source"
fi

percent_decode() {
  local input="$1" out="" i=0 ch hex
  while [ "$i" -lt "${#input}" ]; do
    ch="${input:$i:1}"
    if [ "$ch" = "%" ]; then
      if [ "$((i + 3))" -gt "${#input}" ]; then
        fail validate_inputs "invalid percent-encoding in source URL userinfo"
      fi
      hex="${input:$((i + 1)):2}"
      case "$hex" in
        [0-9A-Fa-f][0-9A-Fa-f])
          # bash 3.2 的 printf 不支持 \x%s 占位拼接，hex 必须字面展开进格式串。
          printf -v ch "\\x$hex"
          i=$((i + 2))
          ;;
        *) fail validate_inputs "invalid percent-encoding in source URL userinfo" ;;
      esac
    fi
    out="$out$ch"
    i=$((i + 1))
  done
  printf '%s' "$out"
}

src_user="$(percent_decode "$src_user_raw")"
src_password="$(percent_decode "$src_password_raw")"
[ -n "$src_user" ] || fail validate_inputs "source user must not be empty"

step_ok validate_inputs

# ---- 临时目录与清理 trap ----------------------------------------------------

workdir="$(mktemp -d)"
created_drill_db=0

cleanup() {
  local rc=$?
  if [ "$created_drill_db" = "1" ]; then
    if PGPASSWORD="$src_password" "${psql_cmd[@]}" -h "$conn_host" -p "$conn_port" \
      -U "$src_user" -d "$src_db" -w -v ON_ERROR_STOP=1 -tA \
      -c "DROP DATABASE IF EXISTS \"$drill_db\"" >/dev/null 2>"$workdir/drop.err"; then
      printf 'step=drop_drill_db status=ok drill_db=%s\n' "$drill_db"
    else
      printf 'step=drop_drill_db status=failed drill_db=%s\n' "$drill_db" >&2
      emit_stderr_redacted "$workdir/drop.err"
      rc=1
    fi
  fi
  rm -rf "$workdir"
  exit "$rc"
}
trap cleanup EXIT

# 客户端 stderr 可能含连接细节：按字面量脱敏解码/编码态密码、源 URL 与演练库
# URL（verify-audit-chain 分支构造）后才输出。
emit_stderr_redacted() {
  local file="$1" line
  [ -f "$file" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line//"$source_url"/[REDACTED_URL]}"
    if [ -n "$drill_url" ]; then
      line="${line//"$drill_url"/[REDACTED_URL]}"
    fi
    if [ -n "$src_password" ]; then
      line="${line//"$src_password"/[REDACTED]}"
    fi
    if [ -n "$src_password_raw" ]; then
      line="${line//"$src_password_raw"/[REDACTED]}"
    fi
    printf '%s\n' "$line" >&2
  done < "$file"
}

# ---- 客户端解析 -------------------------------------------------------------

docker_mode=0
resolve_client() {
  # $1=工具名 $2=覆盖变量值；结果写入全局 resolved_cmd 数组，调用方复制到 <tool>_cmd。
  local tool="$1" override="$2"
  if [ -n "$override" ]; then
    read -r -a resolved_cmd <<< "$override"
  elif command -v "$tool" >/dev/null 2>&1 && [ "$docker_mode" = "0" ] && all_local_clients_present; then
    resolved_cmd=("$tool")
  elif [ "$docker_mode" = "1" ]; then
    resolved_cmd=(docker run --rm -i --user "$(id -u):$(id -g)" \
      --add-host=host.docker.internal:host-gateway \
      -e PGPASSWORD -v "$workdir:$workdir" "$client_image" "$tool")
  else
    fail resolve_clients "no $tool client: install postgresql client tools, set PG_DUMP/PG_RESTORE/PSQL overrides, or make docker available"
  fi
}

all_local_clients_present() {
  command -v pg_dump >/dev/null 2>&1 && command -v pg_restore >/dev/null 2>&1 && command -v psql >/dev/null 2>&1
}

client_mode="override-or-local"
if [ -z "${PG_DUMP:-}" ] && [ -z "${PG_RESTORE:-}" ] && [ -z "${PSQL:-}" ]; then
  if all_local_clients_present; then
    client_mode="local"
  elif command -v docker >/dev/null 2>&1; then
    docker_mode=1
    client_mode="docker"
  else
    fail resolve_clients "neither local postgresql clients nor docker found"
  fi
fi

resolve_client pg_dump "${PG_DUMP:-}"
pg_dump_cmd=("${resolved_cmd[@]}")
resolve_client pg_restore "${PG_RESTORE:-}"
pg_restore_cmd=("${resolved_cmd[@]}")
resolve_client psql "${PSQL:-}"
psql_cmd=("${resolved_cmd[@]}")

conn_host="$src_host"
conn_port="$src_port"
if [ "$docker_mode" = "1" ]; then
  case "$conn_host" in
    localhost|127.0.0.1|::1) conn_host="host.docker.internal" ;;
  esac
fi
step_ok resolve_clients "mode=$client_mode"

psql_query() {
  local db="$1" sql="$2" out rc=0
  out="$(PGPASSWORD="$src_password" "${psql_cmd[@]}" -h "$conn_host" -p "$conn_port" \
    -U "$src_user" -d "$db" -w -v ON_ERROR_STOP=1 -tA -c "$sql" 2>"$workdir/psql.err")" || rc=$?
  if [ "$rc" -ne 0 ]; then
    emit_stderr_redacted "$workdir/psql.err"
    return "$rc"
  fi
  printf '%s' "$out"
}

# ---- 源库 head 与目标库检查 --------------------------------------------------

start_s="$(now_s)"

if ! source_head="$(psql_query "$src_db" 'SELECT version_num FROM alembic_version')"; then
  fail source_head "could not read alembic_version from the source database"
fi
[ -n "$source_head" ] || fail source_head "source alembic_version is empty"
if [ -n "$expected_head" ] && [ "$source_head" != "$expected_head" ]; then
  fail source_head "source head does not match JANUSGATE_BACKUP_EXPECTED_HEAD"
fi
step_ok source_head "alembic_version=$source_head"

if ! target_exists="$(psql_query "$src_db" "SELECT 1 FROM pg_database WHERE datname = '$drill_db'")"; then
  fail target_check "could not check target database existence"
fi
if [ -n "$target_exists" ]; then
  fail target_check "drill database already exists; choose a fresh name (refusing to overwrite)"
fi
step_ok target_check "drill_db=$drill_db absent"

# ---- dump → 建库 → restore ---------------------------------------------------

dump_start="$(now_s)"
if ! PGPASSWORD="$src_password" "${pg_dump_cmd[@]}" -h "$conn_host" -p "$conn_port" \
  -U "$src_user" -d "$src_db" -w -Fc -f "$workdir/source.pgdump" 2>"$workdir/dump.err"; then
  emit_stderr_redacted "$workdir/dump.err"
  fail pg_dump "pg_dump failed"
fi
dump_bytes="$(wc -c < "$workdir/source.pgdump" | tr -d '[:space:]')"
step_ok pg_dump "duration_s=$(( $(now_s) - dump_start )) bytes=$dump_bytes"

if ! psql_query "$src_db" "CREATE DATABASE \"$drill_db\"" >/dev/null; then
  fail create_drill_db "CREATE DATABASE failed"
fi
created_drill_db=1
step_ok create_drill_db "drill_db=$drill_db"

restore_start="$(now_s)"
if ! PGPASSWORD="$src_password" "${pg_restore_cmd[@]}" -h "$conn_host" -p "$conn_port" \
  -U "$src_user" -d "$drill_db" -w --no-owner --no-privileges --exit-on-error \
  "$workdir/source.pgdump" 2>"$workdir/restore.err"; then
  emit_stderr_redacted "$workdir/restore.err"
  fail pg_restore "pg_restore failed"
fi
step_ok pg_restore "duration_s=$(( $(now_s) - restore_start ))"

# ---- 校验：head / 关键表 / 序列 / 索引 ---------------------------------------

if ! drill_head="$(psql_query "$drill_db" 'SELECT version_num FROM alembic_version')"; then
  fail verify_schema "could not read alembic_version from the drill database"
fi
if [ "$drill_head" != "$source_head" ]; then
  fail verify_schema "drill alembic_version does not match the source head"
fi

if ! tables="$(psql_query "$drill_db" "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")"; then
  fail verify_schema "could not list drill tables"
fi
required_tables="audit_events audit_chain_anchors users sessions assets secret_records connector_enrollment_tokens"
for table in $required_tables; do
  if ! printf '%s\n' "$tables" | grep -Fxq "$table"; then
    fail verify_schema "required table missing: $table"
  fi
done
tables_total="$(printf '%s\n' "$tables" | grep -c . || true)"

if ! sequences="$(psql_query "$drill_db" "SELECT count(*) FROM information_schema.sequences WHERE sequence_schema = 'public'")"; then
  fail verify_schema "could not count drill sequences"
fi
if ! indexes="$(psql_query "$drill_db" "SELECT count(*) FROM pg_indexes WHERE schemaname = 'public'")"; then
  fail verify_schema "could not count drill indexes"
fi
case "$sequences" in ''|*[!0-9]*) fail verify_schema "unexpected sequence count" ;; esac
case "$indexes" in ''|*[!0-9]*) fail verify_schema "unexpected index count" ;; esac
[ "$sequences" -gt 0 ] || fail verify_schema "no sequences restored"
[ "$indexes" -gt 0 ] || fail verify_schema "no indexes restored"
step_ok verify_schema "alembic_version=$drill_head tables_total=$tables_total required_tables=7 sequences=$sequences indexes=$indexes"

# ---- 可选审计链校验 -----------------------------------------------------------

if [ -n "$verify_tenant" ]; then
  command -v "$python_bin" >/dev/null 2>&1 || fail verify_audit_chain "python interpreter not found: $python_bin"
  script_dir="$(cd "$(dirname "$0")" && pwd)"
  repo_root="$(dirname "$script_dir")"
  userinfo="${source_url#*://}"
  userinfo="${userinfo%%@*}"
  drill_url="postgresql+asyncpg://${userinfo}@${src_host}:${src_port}/${drill_db}"
  if (cd "$repo_root/backend" && DATABASE_URL="$drill_url" "$python_bin" -m app.cli \
    verify-audit-chain --tenant-id "$verify_tenant" >"$workdir/chain.out" 2>&1); then
    step_ok verify_audit_chain "tenant_id=$verify_tenant"
  else
    emit_stderr_redacted "$workdir/chain.out"
    fail verify_audit_chain "verify-audit-chain failed"
  fi
else
  printf 'step=verify_audit_chain status=skipped reason=JANUSGATE_BACKUP_VERIFY_TENANT_ID_not_set\n'
fi

printf 'drill_result=ok drill_db=%s alembic_version=%s duration_s=%s\n' \
  "$drill_db" "$drill_head" "$(( $(now_s) - start_s ))"