#!/usr/bin/env bash
# In-cluster ai-manager (plan a). Run from WSL in ai-infra-manager/. Never prints secret values.
#   ./scripts/manager.sh secrets              ai-manager/manager-secrets from .env (DB URL pointed at the in-cluster
#                                             Postgres; dashboard passwords and laptop-only keys left out)
#   ./scripts/manager.sh tls                  ai-manager/backend-tls: self-signed cert for the server's public IP
#   ./scripts/manager.sh base                 ServiceAccounts, RBAC, Postgres + 2 Gi PVC, NetworkPolicy
#   ./scripts/manager.sh migrate              local Postgres (docker capstone-postgres) -> in-cluster Postgres, row counts
#                                             (into an EMPTY database: run before apps)
#   ./scripts/manager.sh apps <image>         loop (recommend) + backend / dashboard (TLS NodePort 30800)
#   ./scripts/manager.sh switch laptop|cluster|none   where the agent loop may run (ConfigMap demo/ai-manager-control)
#   ./scripts/manager.sh mode recommend|autonomous    the in-cluster loop's mode (autonomous adds --allow-autonomous)
#   ./scripts/manager.sh status               pods, control, lease holder, last loop lines
# The pull secret ai-manager/dockerhub-pull is created by the user (never by this script).
set -euo pipefail
cd "$(dirname "$0")/.."
NS=ai-manager
kc() { kubectl --request-timeout=30s "$@"; }

secrets() {
  local tmp; tmp=$(mktemp); chmod 600 "$tmp"
  .venv/bin/python - "$tmp" <<'EOF'
import re, sys
skip = {"PROMETHEUS_URL", "DASHBOARD_VIEWER_PASSWORD", "DASHBOARD_OPERATOR_PASSWORD"}
out = []
for line in open(".env"):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    k, v = k.strip(), v.strip()
    if v[:1] in ("'", '"') and v[:1] in v[1:]:          # quoted value: keep what is inside the quotes
        v = v[1:v.index(v[0], 1)]
    else:                                                # dotenv rule: " # ..." after a value is a comment
        v = re.sub(r"\s+#.*$", "", v)                    # (kubectl --from-env-file would keep it)
    if k in skip:
        continue
    if k == "DATABASE_URL":                              # same user / password / db, in-cluster host
        v = re.sub(r"@[^/]+/", "@ai-manager-postgres.ai-manager.svc:5432/", v)
    out.append(f"{k}={v}")
open(sys.argv[1], "w").write("\n".join(out) + "\n")
print("keys:", ", ".join(l.split("=", 1)[0] for l in out))
EOF
  kc -n $NS create secret generic manager-secrets --from-env-file="$tmp" --dry-run=client -o yaml | kc apply -f - >/dev/null
  rm -f "$tmp"
  echo "secret $NS/manager-secrets applied (values not shown)"
}

tls() {
  local ip d; ip=$(cd ../target-app && bash -c 'source ./lib.sh >/dev/null 2>&1; state_get EIP'); d=$(mktemp -d)
  openssl req -x509 -newkey rsa:2048 -nodes -days 365 -keyout "$d/tls.key" -out "$d/tls.crt" \
    -subj "/CN=ai-manager" -addext "subjectAltName=IP:$ip" >/dev/null 2>&1
  kc -n $NS create secret tls backend-tls --cert="$d/tls.crt" --key="$d/tls.key" --dry-run=client -o yaml | kc apply -f - >/dev/null
  openssl x509 -in "$d/tls.crt" -noout -fingerprint -sha256 | sed 's/^/backend-tls /'
  rm -rf "$d"
}

base() {
  kc -n $NS get secret manager-secrets >/dev/null || { echo "missing $NS/manager-secrets (run: secrets)"; exit 1; }
  kc apply -f deploy/manager/ai-manager.yaml
}

apps() {
  local image=${1:?image}
  kc -n $NS get secret dockerhub-pull >/dev/null || { echo "missing $NS/dockerhub-pull (create it first)"; exit 1; }
  kc -n $NS get secret backend-tls >/dev/null || { echo "missing $NS/backend-tls (run: tls)"; exit 1; }
  IMAGE=$image envsubst '${IMAGE}' < deploy/manager/ai-manager-apps.yaml | kc apply -f -
}

migrate() {
  local dump; dump=$(mktemp); chmod 600 "$dump"
  kc -n $NS rollout status statefulset/ai-manager-postgres --timeout=180s
  docker exec capstone-postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-privileges' > "$dump"
  echo "dump $(wc -c < "$dump") bytes"
  kc -n $NS exec -i ai-manager-postgres-0 -- sh -c 'psql -v ON_ERROR_STOP=1 -q -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < "$dump" >/dev/null
  rm -f "$dump"
  local q="select string_agg(t || '=' || n, ' ' order by t) from (select relname t, n_live_tup n from pg_stat_user_tables) x"
  local cnt="select string_agg(format('%s=%s', table_name, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I', table_name), false, true, '')))[1]::text), ' ' order by table_name) from information_schema.tables where table_schema='public'"
  echo "laptop : $(docker exec capstone-postgres sh -c "psql -tA -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"$cnt\"")"
  echo "cluster: $(kc -n $NS exec ai-manager-postgres-0 -- sh -c "psql -tA -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"$cnt\"")"
}

switch() {
  local where=${1:?laptop|cluster|none}
  [[ $where =~ ^(laptop|cluster|none)$ ]] || { echo "laptop|cluster|none"; exit 2; }
  kc -n demo create configmap ai-manager-control --from-literal=loop_location="$where" --dry-run=client -o yaml \
    | kc apply -f - >/dev/null
  echo "loop_location=$where (the other loop goes IDLE at its next pass; a lease held elsewhere expires within 90 s)"
}

mode() {
  local m=${1:?recommend|autonomous} args
  case $m in
    recommend) args='["python","-m","agents.loop","--mode","recommend","--policy","hybrid_p1","--interval","30"]' ;;
    autonomous) args='["python","-m","agents.loop","--mode","autonomous","--allow-autonomous","--policy","hybrid_p1","--interval","30"]' ;;
    *) echo "recommend|autonomous"; exit 2 ;;
  esac
  kc -n $NS patch deploy ai-manager-loop --type json -p "[{\"op\":\"replace\",\"path\":\"/spec/template/spec/containers/0/args\",\"value\":$args}]"
}

status() {
  kc -n $NS get pods -o wide --no-headers | awk '{print "  ", $1, $2, $3, $7}'
  echo "  control: $(kc -n demo get configmap ai-manager-control -o jsonpath='{.data.loop_location}' 2>/dev/null || echo 'none set (= laptop)')"
  echo "  lease:   $(kc -n demo get lease ai-manager-loop -o jsonpath='{.spec.holderIdentity} renewed {.spec.renewTime}' 2>/dev/null || echo 'no lease')"
  kc -n $NS logs deploy/ai-manager-loop --tail=5 2>/dev/null | sed 's/^/  loop| /' || true
}

case "${1:-}" in
  secrets) secrets ;;
  tls) tls ;;
  base) base ;;
  apps) apps "${2:-}" ;;
  migrate) migrate ;;
  switch) switch "${2:-}" ;;
  mode) mode "${2:-}" ;;
  status) status ;;
  *) sed -n '2,13p' "$0"; exit 2 ;;
esac
