#!/usr/bin/env bash
# Claims Shield — local PostgreSQL 16 "hospital EHR" for federation, running inside the Exasol VM.
#
# * podman container `ehr-postgres`, data in the named volume `ehr-pgdata`, restart=always
# * published on the VM at :5432 -> Exasol reaches it at 10.88.0.1:5432 (podman bridge gateway)
# * two roles: postgres (admin, used only for seeding) and exasol_reader (SELECT-only, used by the
#   Exasol virtual schema). Passwords are generated once into ~/.exasol-starter-kit/credentials (600)
#   and shipped to the VM in a 600 env file, never on a command line.
# * To use Neon.tech instead later: only the Exasol CONNECTION (federation/sql/10_federation.sql) changes.
set -euo pipefail
CRED="$HOME/.exasol-starter-kit/credentials"
DEPLOY_DIR="${EXASOL_DEPLOYMENT_DIR:-$HOME/.exasol/personal/deployments/default}"
for name in ehr_postgres_admin_password ehr_postgres_reader_password; do
  if [ ! -s "$CRED/$name" ]; then
    (umask 077; python3 -c "import secrets; print(secrets.token_urlsafe(24))" > "$CRED/$name")
    echo "generated $CRED/$name"
  fi
done
SSH_PORT="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['connection']['sshPort'])" "$DEPLOY_DIR/deployment.json")"
SSH_OPTS=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -i "$DEPLOY_DIR/local/node_access.pem")
vm() { ssh "${SSH_OPTS[@]}" -p "$SSH_PORT" root@127.0.0.1 "$@"; }

TMP="$(mktemp)"; trap 'rm -f "$TMP"' EXIT
chmod 600 "$TMP"
printf 'POSTGRES_PASSWORD=%s\nPOSTGRES_DB=ehr\n' "$(cat "$CRED/ehr_postgres_admin_password")" > "$TMP"
vm "mkdir -p /root/ehr && chmod 700 /root/ehr"
scp "${SSH_OPTS[@]}" -P "$SSH_PORT" -q "$TMP" root@127.0.0.1:/root/ehr/postgres.env
vm "chmod 600 /root/ehr/postgres.env"

if vm "podman container exists ehr-postgres"; then
  vm "podman start ehr-postgres >/dev/null" && echo "ehr-postgres already exists - started"
else
  vm "podman run -d --name ehr-postgres --restart=always --env-file /root/ehr/postgres.env \
        -p 5432:5432 -v ehr-pgdata:/var/lib/postgresql/data docker.io/library/postgres:16 >/dev/null"
  echo "ehr-postgres created"
fi
for i in $(seq 1 30); do
  vm "podman exec ehr-postgres pg_isready -U postgres -d ehr -q" && break
  sleep 2
done
vm "podman exec ehr-postgres pg_isready -U postgres -d ehr"
# Exasol's JVM / DB timezone is 'CET'; Debian 13's tzdata dropped legacy zone names like CET (moved to
# tzdata-legacy), and PostgreSQL then rejects the JDBC TimeZone startup parameter. Install it once.
if ! vm "podman exec ehr-postgres test -e /usr/share/zoneinfo/CET"; then
  vm "podman exec ehr-postgres sh -c 'apt-get update -qq && apt-get install -y -qq tzdata-legacy >/dev/null' && podman restart ehr-postgres >/dev/null"
  for i in $(seq 1 30); do vm "podman exec ehr-postgres pg_isready -U postgres -d ehr -q" && break; sleep 2; done
  echo "installed tzdata-legacy (CET) in ehr-postgres"
fi
