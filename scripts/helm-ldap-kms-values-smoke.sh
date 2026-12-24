#!/usr/bin/env bash
# Render-level guard: LDAP/KMS non-sensitive values must land in the ConfigMap
# from config.* (legacy secret.* still renders when config is empty), and secret
# material must stay in the Secret. No cluster required.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

command -v helm >/dev/null 2>&1 || {
  printf 'helm is required for Helm LDAP/KMS values smoke\n' >&2
  exit 1
}

rendered="$(mktemp)"
failure_log="$(mktemp)"
values_defaults="$(mktemp)"
values_config="$(mktemp)"
values_legacy="$(mktemp)"
values_precedence="$(mktemp)"
values_existing="$(mktemp)"
values_disable="$(mktemp)"
values_empty_enabled="$(mktemp)"

cleanup() {
  rm -f "$rendered" "$failure_log" \
    "$values_defaults" "$values_config" "$values_legacy" \
    "$values_precedence" "$values_existing" "$values_disable" \
    "$values_empty_enabled"
}
trap cleanup EXIT

# Placeholders only. Do not echo rendered Secret bodies.
secret_key='ci-secret-key-ci-secret-key-ci-secret-key-32'
database_url='postgresql+asyncpg://janusgate:janusgate@postgresql:5432/janusgate'
kms_token='render-smoke-kms-token'
ldap_bind_password='render-smoke-ldap-bind'

write_secret_material() {
  local path="$1"
  cat >"$path" <<EOF
secret:
  secretKey: "$secret_key"
  databaseUrl: "$database_url"
  kmsToken: "$kms_token"
  ldapBindPassword: "$ldap_bind_password"
EOF
}

write_secret_material "$values_defaults"

cat >"$values_config" <<EOF
secret:
  secretKey: "$secret_key"
  databaseUrl: "$database_url"
  kmsToken: "$kms_token"
  ldapBindPassword: "$ldap_bind_password"
config:
  ldapEnabled: true
  ldapUrl: "ldaps://ldap.example.test:636"
  ldapBindDn: "cn=svc,dc=example,dc=test"
  ldapBaseDn: "ou=people,dc=example,dc=test"
  ldapTenantId: "acme"
  ldapUserFilter: "(mail={username})"
  ldapTimeoutSeconds: "8"
  ldapAutoProvision: true
  kmsProvider: "external-http"
  kmsHttpAddr: "https://kms.example.test"
  kmsKeyId: "key-sample"
  kmsHttpTimeoutSeconds: "9"
EOF

cat >"$values_legacy" <<EOF
secret:
  secretKey: "$secret_key"
  databaseUrl: "$database_url"
  kmsToken: "$kms_token"
  ldapBindPassword: "$ldap_bind_password"
  kmsProvider: "aws-kms"
  kmsHttpAddr: "https://kms.legacy.test"
  kmsKeyId: "legacy-key"
  kmsHttpTimeoutSeconds: "11"
  ldapEnabled: true
  ldapUrl: "ldaps://ldap.legacy.test:636"
  ldapBindDn: "cn=legacy,dc=example,dc=test"
  ldapBaseDn: "ou=legacy,dc=example,dc=test"
  ldapTenantId: "legacy-tenant"
  ldapUserFilter: "(uid={username})"
  ldapTimeoutSeconds: "12"
  ldapAutoProvision: true
EOF

cat >"$values_precedence" <<EOF
secret:
  secretKey: "$secret_key"
  databaseUrl: "$database_url"
  kmsToken: "$kms_token"
  ldapBindPassword: "$ldap_bind_password"
  kmsProvider: "external-http"
  kmsKeyId: "secret-key-id"
  ldapEnabled: false
config:
  kmsProvider: "aws-kms"
  kmsKeyId: "config-key-id"
  ldapEnabled: true
EOF

cat >"$values_existing" <<EOF
secret:
  existingSecret: janusgate-backend-secret
config:
  ldapEnabled: true
  ldapUrl: "ldaps://ldap.example.test:636"
  kmsProvider: "external-http"
  kmsHttpAddr: "https://kms.example.test"
  kmsKeyId: "key-sample"
EOF

cat >"$values_disable" <<EOF
secret:
  secretKey: "$secret_key"
  databaseUrl: "$database_url"
  kmsToken: "$kms_token"
  ldapBindPassword: "$ldap_bind_password"
  ldapEnabled: true
  ldapAutoProvision: true
config:
  ldapEnabled: false
  ldapAutoProvision: false
EOF

cat >"$values_empty_enabled" <<EOF
secret:
  secretKey: "$secret_key"
  databaseUrl: "$database_url"
  kmsToken: "$kms_token"
  ldapBindPassword: "$ldap_bind_password"
  ldapEnabled: true
config:
  ldapEnabled: ""
EOF

assert_render() {
  local label="$1"
  local values="$2"
  shift 2
  helm template janusgate deploy/helm/janusgate -f "$values" >"$rendered"
  python3 - "$rendered" "$label" "$kms_token" "$ldap_bind_password" "$secret_key" "$database_url" "$@" <<'PY'
import sys
from pathlib import Path

path, label, kms_token, ldap_bind_password, secret_key, database_url, *expect_args = sys.argv[1:]
text = Path(path).read_text()
docs = []
current = []
for line in text.splitlines():
    if line.strip() == "---":
        if current:
            docs.append("\n".join(current))
            current = []
        continue
    current.append(line)
if current:
    docs.append("\n".join(current))

def kind_of(doc):
    for line in doc.splitlines():
        if line.startswith("kind:"):
            return line.split(":", 1)[1].strip()
    return ""

def mapping(doc, section):
    found = {}
    in_section = False
    for line in doc.splitlines():
        if line.startswith(section + ":"):
            in_section = True
            continue
        if not in_section:
            continue
        if line and not line.startswith(" "):
            break
        if line.startswith("  ") and not line.startswith("   ") and ":" in line:
            key, _, val = line.strip().partition(":")
            found[key] = val.strip()
    return found

configmaps = [doc for doc in docs if kind_of(doc) == "ConfigMap"]
secrets = [doc for doc in docs if kind_of(doc) == "Secret"]
if len(configmaps) != 1:
    raise SystemExit("%s: expected 1 ConfigMap, found %s" % (label, len(configmaps)))
cm = mapping(configmaps[0], "data")

expects = {}
no_secret = False
index = 0
while index < len(expect_args):
    item = expect_args[index]
    if item == "--no-secret":
        no_secret = True
        index += 1
        continue
    expects[item] = expect_args[index + 1]
    index += 2

if no_secret:
    if secrets:
        raise SystemExit("%s: Secret rendered while secret.existingSecret is set" % label)
else:
    if len(secrets) != 1:
        raise SystemExit("%s: expected 1 Secret, found %s" % (label, len(secrets)))

for key, expected in expects.items():
    actual = cm.get(key)
    if actual != expected:
        raise SystemExit("%s: ConfigMap %s mismatch or empty" % (label, key))

for key in ("KMS_TOKEN", "LDAP_BIND_PASSWORD", "SECRET_KEY", "DATABASE_URL"):
    if key in cm:
        raise SystemExit("%s: %s leaked into ConfigMap" % (label, key))

if not no_secret:
    secret = mapping(secrets[0], "stringData")
    if secret.get("KMS_TOKEN") != '"%s"' % kms_token:
        raise SystemExit("%s: Secret KMS_TOKEN mismatch" % label)
    if secret.get("LDAP_BIND_PASSWORD") != '"%s"' % ldap_bind_password:
        raise SystemExit("%s: Secret LDAP_BIND_PASSWORD mismatch" % label)
    non_sensitive = (
        "LDAP_ENABLED",
        "LDAP_URL",
        "LDAP_BIND_DN",
        "LDAP_BASE_DN",
        "LDAP_TENANT_ID",
        "LDAP_USER_FILTER",
        "LDAP_TIMEOUT_SECONDS",
        "LDAP_AUTO_PROVISION",
        "KMS_PROVIDER",
        "KMS_HTTP_ADDR",
        "KMS_KEY_ID",
        "KMS_HTTP_TIMEOUT_SECONDS",
    )
    for key in non_sensitive:
        if key in secret:
            raise SystemExit("%s: non-sensitive %s rendered into Secret" % (label, key))
    if "SECRET_KEY" not in secret or "DATABASE_URL" not in secret:
        raise SystemExit("%s: Secret missing SECRET_KEY or DATABASE_URL" % label)

for doc in docs:
    if kind_of(doc) == "Secret":
        continue
    if kms_token in doc or ldap_bind_password in doc or secret_key in doc or database_url in doc:
        raise SystemExit("%s: secret material rendered outside Secret" % label)
PY
}

assert_render "defaults" "$values_defaults" \
  ANSIBLE_PLAYBOOK_ROOT '"deploy/ansible/playbooks"' \
  ANSIBLE_RUNTIME_ROOT '"/tmp/janusgate-ansible-runtime"' \
  ANSIBLE_PLAYBOOK_EXECUTABLE '"ansible-playbook"' \
  ANSIBLE_PLAYBOOK_TIMEOUT_SECONDS '"300"' \
  ANSIBLE_PLAYBOOK_MEMORY_LIMIT_MB '"0"' \
  ANSIBLE_PLAYBOOK_CPU_LIMIT_SECONDS '"0"' \
  WORKER_HEARTBEAT_FILE '"/tmp/janusgate-worker.heartbeat"' \
  WORKER_READY_FILE '"/tmp/janusgate-worker.ready"' \
  KMS_PROVIDER '"local"' \
  KMS_HTTP_ADDR '""' \
  KMS_KEY_ID '""' \
  KMS_HTTP_TIMEOUT_SECONDS '"5"' \
  LDAP_ENABLED '"false"' \
  LDAP_URL '""' \
  LDAP_BIND_DN '""' \
  LDAP_BASE_DN '""' \
  LDAP_TENANT_ID '"default"' \
  LDAP_USER_FILTER '"(uid={username})"' \
  LDAP_TIMEOUT_SECONDS '"5"' \
  LDAP_AUTO_PROVISION '"false"'

assert_render "config" "$values_config" \
  LDAP_ENABLED '"true"' \
  LDAP_URL '"ldaps://ldap.example.test:636"' \
  LDAP_BIND_DN '"cn=svc,dc=example,dc=test"' \
  LDAP_BASE_DN '"ou=people,dc=example,dc=test"' \
  LDAP_TENANT_ID '"acme"' \
  LDAP_USER_FILTER '"(mail={username})"' \
  LDAP_TIMEOUT_SECONDS '"8"' \
  LDAP_AUTO_PROVISION '"true"' \
  KMS_PROVIDER '"external-http"' \
  KMS_HTTP_ADDR '"https://kms.example.test"' \
  KMS_KEY_ID '"key-sample"' \
  KMS_HTTP_TIMEOUT_SECONDS '"9"'

assert_render "legacy-secret" "$values_legacy" \
  LDAP_ENABLED '"true"' \
  LDAP_URL '"ldaps://ldap.legacy.test:636"' \
  LDAP_BIND_DN '"cn=legacy,dc=example,dc=test"' \
  LDAP_BASE_DN '"ou=legacy,dc=example,dc=test"' \
  LDAP_TENANT_ID '"legacy-tenant"' \
  LDAP_USER_FILTER '"(uid={username})"' \
  LDAP_TIMEOUT_SECONDS '"12"' \
  LDAP_AUTO_PROVISION '"false"' \
  KMS_PROVIDER '"aws-kms"' \
  KMS_HTTP_ADDR '"https://kms.legacy.test"' \
  KMS_KEY_ID '"legacy-key"' \
  KMS_HTTP_TIMEOUT_SECONDS '"11"'

assert_render "config-precedence" "$values_precedence" \
  KMS_PROVIDER '"aws-kms"' \
  KMS_KEY_ID '"config-key-id"' \
  LDAP_ENABLED '"true"'

# ldapEnabled: defaults → false; legacy-secret (config unset) → true; explicit false wins.
assert_render "explicit-disable" "$values_disable" \
  LDAP_ENABLED '"false"' \
  LDAP_AUTO_PROVISION '"false"'

assert_render "empty-ldap-enabled" "$values_empty_enabled" \
  LDAP_ENABLED '"true"'

assert_render "existing-secret" "$values_existing" --no-secret \
  LDAP_ENABLED '"true"' \
  LDAP_URL '"ldaps://ldap.example.test:636"' \
  KMS_PROVIDER '"external-http"' \
  KMS_HTTP_ADDR '"https://kms.example.test"' \
  KMS_KEY_ID '"key-sample"'

# With neither inline key, the required Secret is supplied out of band.
helm template janusgate deploy/helm/janusgate >"$rendered"
grep -q 'name: janusgate-secret' "$rendered"
if grep -q '^kind: Secret$' "$rendered"; then exit 1; fi

if helm template janusgate deploy/helm/janusgate --set secret.databaseUrl="$database_url" >"$rendered" 2>"$failure_log"; then
  printf 'expected fail-closed render when secret.secretKey is missing\n' >&2
  exit 1
fi
if ! grep -q 'secret.secretKey is required unless secret.existingSecret is set' "$failure_log"; then
  printf 'fail-closed render did not report missing secret.secretKey\n' >&2
  exit 1
fi

if helm template janusgate deploy/helm/janusgate \
  --set secret.secretKey="$secret_key" \
  >"$rendered" 2>"$failure_log"; then
  printf 'expected fail-closed render when secret.databaseUrl is missing\n' >&2
  exit 1
fi
if ! grep -q 'secret.databaseUrl is required unless secret.existingSecret is set' "$failure_log"; then
  printf 'fail-closed render did not report missing secret.databaseUrl\n' >&2
  exit 1
fi

python3 - "$values_defaults" "$secret_key" "$database_url" <<'PY'
import subprocess
import sys

values_file, secret_key, database_url = sys.argv[1:]


def render(enabled: bool) -> str:
    command = [
        "helm",
        "template",
        "janusgate",
        "deploy/helm/janusgate",
        "-f",
        values_file,
    ]
    if enabled:
        command.append("--set=worker.enabled=true")
    return subprocess.check_output(command, text=True)


def documents(text: str) -> list[str]:
    return [doc for doc in text.split("\n---\n") if doc.strip()]


def kind_of(doc: str) -> str:
    for line in doc.splitlines():
        if line.startswith("kind:"):
            return line.split(":", 1)[1].strip()
    return ""


def is_worker_deployment(doc: str) -> bool:
    if kind_of(doc) != "Deployment":
        return False
    metadata = doc.split("\nspec:", 1)[0]
    return "\n  name: janusgate-worker\n" in metadata or metadata.rstrip().endswith(
        "\n  name: janusgate-worker"
    )


def assert_worker(doc: str) -> None:
    required = (
        "\n  replicas: 1\n",
        "runAsNonRoot: true",
        "runAsUser: 1000",
        "readOnlyRootFilesystem: true",
        "allowPrivilegeEscalation: false",
        "configMapRef:",
        "name: janusgate-config",
        "secretRef:",
        "name: janusgate-secret",
        "terminationGracePeriodSeconds: 60",
        "preStop:",
        "livenessProbe:",
        "readinessProbe:",
        'WORKER_HEARTBEAT_FILE',
        "time.time()-os.stat(p).st_mtime<60",
        'WORKER_READY_FILE',
        "time.time()-os.stat(p).st_mtime<45",
        "mountPath: /tmp",
        "emptyDir: {}",
        'command: ["python", "-m", "app.worker"]',
    )
    for needle in required:
        if needle not in doc:
            raise SystemExit("worker deployment missing %s" % needle)
    if "containerPort:" in doc:
        raise SystemExit("worker deployment must not publish a port")
    for secret in (secret_key, database_url):
        if secret in doc:
            raise SystemExit("worker deployment rendered secret material")
    if "app.kubernetes.io/name: janusgate\n" in doc:
        raise SystemExit("worker pod labels must not match the API Service selector")


disabled = render(False)
disabled_workers = [doc for doc in documents(disabled) if is_worker_deployment(doc)]
if disabled_workers:
    raise SystemExit("default render included a worker Deployment")
if "\nkind: HorizontalPodAutoscaler\n" in disabled and "janusgate-worker" in disabled:
    raise SystemExit("default render scaled the worker")

enabled = render(True)
enabled_workers = [doc for doc in documents(enabled) if is_worker_deployment(doc)]
if len(enabled_workers) != 1:
    raise SystemExit("worker.enabled=true rendered %s worker Deployments" % len(enabled_workers))
assert_worker(enabled_workers[0])
hpa_targets = [
    doc
    for doc in documents(enabled)
    if kind_of(doc) == "HorizontalPodAutoscaler" and "janusgate-worker" in doc
]
if hpa_targets:
    raise SystemExit("worker.enabled=true rendered a worker HPA")
PY

if ! grep -q 'terminationGracePeriodSeconds: 60' deploy/helm/janusgate/values.yaml; then
  printf 'worker terminationGracePeriodSeconds must be 60\n' >&2
  exit 1
fi
if ! grep -q 'stop_grace_period: 60s' docker-compose.yml; then
  printf 'compose worker stop_grace_period must be 60s\n' >&2
  exit 1
fi

printf 'Helm LDAP/KMS values smoke passed.\n'
