#!/usr/bin/env bash
# Claims Shield — local FHIR R4 server (HAPI FHIR, the open-source reference implementation) inside the Exasol VM.
#
# Stands in for an EHR's FHIR API (Epic, Oracle Health, ABDM ...) so the connector can be built and tested end
# to end without a hospital. Synthetic data only (fhir/seed_fhir.py).
# * container `shield-fhir`, port 8090 on the VM IP, data in volume `shield-fhir-data`
# * hard memory cap (heap 448 MB + bounded metaspace/code cache, container 900 MB) so it can never squeeze the Exasol database in the same VM
# * open (no auth): local demo. The connector's SMART Backend Services auth is what you use against Epic.
set -euo pipefail
DEPLOY_DIR="${EXASOL_DEPLOYMENT_DIR:-$HOME/.exasol/personal/deployments/default}"
SSH_PORT="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['connection']['sshPort'])" "$DEPLOY_DIR/deployment.json")"
SSH_OPTS=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -i "$DEPLOY_DIR/local/node_access.pem")
vm() { ssh "${SSH_OPTS[@]}" -p "$SSH_PORT" root@127.0.0.1 "$@"; }
IMAGE="docker.io/hapiproject/hapi:v7.6.0"

if ! vm "podman container exists shield-fhir"; then
  vm "podman run -d --name shield-fhir --restart=always -p 8090:8080 --memory 900m \
      -v shield-fhir-data:/data \
      -e JAVA_TOOL_OPTIONS='-Xms192m -Xmx448m -XX:MaxMetaspaceSize=192m -XX:ReservedCodeCacheSize=64m -Xss512k -XX:+UseSerialGC -XX:TieredStopAtLevel=1' \
      -e spring.datasource.url='jdbc:h2:file:/data/hapi;DB_CLOSE_ON_EXIT=FALSE' \
      -e hapi.fhir.fhir_version=R4 -e hapi.fhir.default_page_size=100 -e hapi.fhir.max_page_size=500 \
      -e hapi.fhir.allow_external_references=true -e hapi.fhir.bulk_export_enabled=true \
      $IMAGE >/dev/null"
  echo "shield-fhir created ($IMAGE)"
else
  vm "podman start shield-fhir >/dev/null"
fi
IP="$(vm "ip -4 addr show eth0" | sed -n 's/.*inet \([0-9.]*\)\/.*/\1/p' | head -1)"
for i in $(seq 1 90); do
  if curl -s -o /dev/null --max-time 3 "http://$IP:8090/fhir/metadata"; then
    echo "FHIR R4 server: http://$IP:8090/fhir"; exit 0
  fi
  sleep 2
done
echo "FHIR server did not become ready (check: podman logs shield-fhir)" >&2; exit 1
